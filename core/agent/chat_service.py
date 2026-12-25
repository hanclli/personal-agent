"""多轮对话编排服务（Phase 2 + Phase 3 记忆检索与异步提取投递）。"""
from dataclasses import dataclass, field
import logging
from uuid import UUID

from core.context.builder import ContextBuilder
from core.skills.loader import build_skill_context
from core.ports.llm import ChatMessage, ChatModelProvider, EmbeddingProvider, StreamChunk
from core.ports.memory import AsyncJobQueue, MemoryRepo
from core.ports.storage import ConversationRepo

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_PROMPT = (
    "你是一个长期陪伴用户的个人 AI Agent。"
    "请保持清晰、坦诚、有条理地回答；不要编造用户未曾提过的经历。"
)

CAPABILITY_PROMPT = (
    "身份与能力边界（必须严格遵守）："
    "1. 你的身份是部署在用户服务器上的「Personal Agent Runtime」系统（Python + FastAPI + Worker + PostgreSQL + Web UI），"
    "你的自身源码真实存在于工作区目录（apps/、core/、adapters/、infrastructure/、tests/ 等）。"
    "底层大模型（如 Qwen/Ollama）只是你的推理引擎，绝不要把自己当成「阿里云闭源模型权重」或声称「没有自己的源码」。"
    "2. 你可以审查（review）自己的代码：用户在「代码自审」页面点击「立即审查我的代码」后，"
    "后台 Worker 会自动读取工作区全部源码、分批分析并生成结构化审查报告；"
    "用户也可以在「代码自审」页下方的「咨询代码合理性」直接针对具体文件提问，或在「自我改造」页让你拉 Git 分支改代码并跑 pytest。"
    "3. 当前聊天窗口本身不直接读写磁盘文件，当用户问「能否 review 自己的代码」时，请明确回答「可以」，并引导去「代码自审」页面查看或触发审查，或在本对话上传文件附件讨论。"
)


MAX_ATTACHMENT_CHARS = 20_000


@dataclass
class ChatAttachment:
    """随对话一起上传的文本附件（前端读文件后以文本传入）。

    只支持纯文本内容：图片/PDF 等二进制文件当前文本模型无法解析，
    由前端在选择时直接拦截提示，不会走到这里。
    """

    name: str
    text: str = ""
    image_data_url: str = ""


@dataclass
class ChatTurnResult:
    conversation_id: UUID
    user_message_id: UUID
    assistant_message_id: UUID
    reply: str
    model: str = ""
    usage: dict = field(default_factory=dict)
    retrieved_memory_ids: list[str] = field(default_factory=list)


class ConversationNotFoundError(LookupError):
    pass


class ChatService:
    def __init__(
        self,
        repo: ConversationRepo,
        llm: ChatModelProvider,
        *,
        memory_repo: MemoryRepo | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        job_queue: AsyncJobQueue | None = None,
        context_builder: ContextBuilder | None = None,
        history_window: int = 20,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    ) -> None:
        self._repo = repo
        self._llm = llm
        self._memory_repo = memory_repo
        self._embedding = embedding_provider
        self._job_queue = job_queue
        self._context_builder = context_builder or ContextBuilder()
        self._history_window = history_window
        self._system_prompt = system_prompt

    @staticmethod
    def _extract_images(attachments: list[ChatAttachment] | None) -> list[str]:
        return [a.image_data_url for a in (attachments or []) if a.image_data_url]

    @staticmethod
    def _build_local_vision_provider():
        from adapters.llm.openai_compatible import OpenAICompatibleChatProvider
        from infrastructure.config.models_config import ChatEndpointConfig
        return OpenAICompatibleChatProvider(
            ChatEndpointConfig(
                provider="ollama",
                base_url="http://ollama:11434/v1",
                model="qwen2.5vl:3b",
                timeout=180.0,
                max_retries=0,
            )
        )

    @staticmethod
    def _build_llm_content(content: str, attachments: list[ChatAttachment] | None) -> tuple[str, list[dict]]:
        # 附件文本拼进用户消息正文存入历史，后续轮次 LLM 仍能看到附件全文；
        # 每个附件在服务端再截断一次，防止前端绕过限制塞入超长文本
        llm_content = content
        attachment_meta: list[dict] = []
        if attachments:
            blocks: list[str] = []
            for att in attachments:
                if att.image_data_url:
                    attachment_meta.append({"name": att.name[:255], "type": "image"})
                    blocks.append(f"[图片附件: {att.name}]")
                    continue
                text = att.text[:MAX_ATTACHMENT_CHARS]
                attachment_meta.append(
                    {
                        "name": att.name[:255],
                        "chars": len(text),
                        "truncated": len(att.text) > MAX_ATTACHMENT_CHARS,
                    }
                )
                blocks.append(f"=== 附件: {att.name} ===\n{text}\n=== 附件结束 ===")
            llm_content = (
                content + "\n\n" + "\n\n".join(blocks)
                if content.strip()
                else "\n\n".join(blocks)
            )
        return llm_content, attachment_meta

    async def _build_context(self, content: str, user_id: UUID) -> tuple[str, list[str]]:
        # 记忆检索并组装系统提示词；末尾固定追加能力边界说明，防止小模型编造不存在的能力
        retrieved_ids: list[str] = []
        system_prompt = self._system_prompt
        if self._memory_repo is not None:
            qvec: list[float] | None = None
            emodel = ""
            # 记忆检索只用用户原话：纯附件（无文字）时跳过向量检索，避免对文件内容做语义检索污染记忆
            if self._embedding is not None and content.strip():
                emodel = self._embedding.model_name
                try:
                    vecs = await self._embedding.embed([content])
                    qvec = vecs[0] if vecs else None
                except Exception as exc:
                    logger.warning("query embedding failed, degrading to keyword search: %s", type(exc).__name__)
            retrieved = (
                await self._memory_repo.hybrid_search(
                    user_id, content, qvec, embedding_model=emodel, limit=8
                )
                if content.strip()
                else []
            )
            profile_items = await self._memory_repo.list_profile_items(user_id)
            retrieved_ids = [str(r.memory.memory_id) for r in retrieved]
            system_prompt = self._context_builder.build_system_prompt(
                retrieved, profile_items
            )
        skill_ctx = await build_skill_context(content)
        extra = "\n\n" + skill_ctx if skill_ctx else ""
        return system_prompt + "\n\n" + CAPABILITY_PROMPT + extra, retrieved_ids

    async def send_message_stream(
        self,
        content: str,
        *,
        conversation_id: UUID | None = None,
        model: str | None = None,
        temperature: float | None = None,
        attachments: list[ChatAttachment] | None = None,
    ):
        # 与 send_message 共用同一套准备逻辑（建会话/存用户消息/记忆检索/拼历史），仅 LLM 调用改为流式逐块产出
        user_id = await self._repo.ensure_default_user()
        llm_content, attachment_meta = self._build_llm_content(content, attachments)
        if conversation_id is None:
            title_source = content.strip() or (attachments[0].name if attachments else "")
            conv = await self._repo.create_conversation(
                user_id=user_id, title=title_source[:60]
            )
            conversation_id = conv.conversation_id
        else:
            existing = await self._repo.get_conversation(conversation_id)
            if existing is None:
                raise ConversationNotFoundError(
                    f"Conversation not found: {conversation_id}"
                )
        user_msg = await self._repo.add_message(
            conversation_id=conversation_id,
            user_id=user_id,
            role="user",
            content=llm_content,
            metadata={"attachments": attachment_meta} if attachment_meta else None,
        )
        yield {"type": "meta", "conversation_id": str(conversation_id), "user_message_id": str(user_msg.message_id)}
        system_prompt, retrieved_ids = await self._build_context(content, user_id)
        history = await self._repo.list_messages(
            conversation_id=conversation_id, limit=self._history_window
        )
        images = self._extract_images(attachments)
        llm_messages = [ChatMessage(role="system", content=system_prompt)]
        llm_messages.extend(
            ChatMessage(role=m.role, content=m.content) for m in history
        )
        if images and llm_messages and llm_messages[-1].role == "user":
            llm_messages[-1].images = images
        active_llm = self._build_local_vision_provider() if images else self._llm
        active_model = "qwen2.5vl:3b" if images else model
        full = ""
        resp_model = ""
        usage: dict = {}
        stream_fn = getattr(active_llm, "chat_stream", None)
        if stream_fn is None:
            # 旧实现/测试桩没有流式接口时用一次性调用包成单个增量块，保证上层契约不变
            resp = await self._llm.chat(llm_messages, model=model, temperature=temperature)
            full = resp.content
            resp_model = resp.model
            usage = resp.usage or {}
            if full:
                yield {"type": "delta", "content": full}
        else:
            async for chunk in stream_fn(llm_messages, model=active_model, temperature=temperature):
                if chunk.model:
                    resp_model = chunk.model
                if chunk.usage:
                    usage = chunk.usage
                if chunk.content_delta:
                    full += chunk.content_delta
                    yield {"type": "delta", "content": chunk.content_delta}
        assistant_msg = await self._repo.add_message(
            conversation_id=conversation_id,
            user_id=user_id,
            role="assistant",
            content=full,
            metadata={
                "model": resp_model,
                "usage": usage,
                "retrieved_memory_ids": retrieved_ids,
            },
        )
        if self._job_queue is not None:
            await self._job_queue.enqueue(
                "extract_memory",
                {
                    "user_id": str(user_id),
                    "conversation_id": str(conversation_id),
                    "user_message_id": str(user_msg.message_id),
                    "user_content": content if content.strip() else llm_content[:2000],
                    "assistant_content": full,
                },
            )
        yield {
            "type": "done",
            "conversation_id": str(conversation_id),
            "assistant_message_id": str(assistant_msg.message_id),
            "reply": full,
            "model": resp_model,
            "usage": usage,
            "retrieved_memory_ids": retrieved_ids,
        }

    async def send_message(
        self,
        content: str,
        *,
        conversation_id: UUID | None = None,
        model: str | None = None,
        temperature: float | None = None,
        attachments: list[ChatAttachment] | None = None,
    ) -> ChatTurnResult:
        user_id = await self._repo.ensure_default_user()

        llm_content, attachment_meta = self._build_llm_content(content, attachments)

        if conversation_id is None:
            # 纯附件首条消息时用第一个附件名做会话标题，避免空标题
            title_source = content.strip() or (
                attachments[0].name if attachments else ""
            )
            conv = await self._repo.create_conversation(
                user_id=user_id, title=title_source[:60]
            )
            conversation_id = conv.conversation_id
        else:
            existing = await self._repo.get_conversation(conversation_id)
            if existing is None:
                raise ConversationNotFoundError(
                    f"Conversation not found: {conversation_id}"
                )

        user_msg = await self._repo.add_message(
            conversation_id=conversation_id,
            user_id=user_id,
            role="user",
            content=llm_content,
            metadata={"attachments": attachment_meta} if attachment_meta else None,
        )

        # Phase 3: 混合检索相关长期记忆 + 画像，组装事实/推测分离的系统上下文（流式/非流式共用）
        system_prompt, retrieved_ids = await self._build_context(content, user_id)

        history = await self._repo.list_messages(
            conversation_id=conversation_id, limit=self._history_window
        )
        llm_messages = [ChatMessage(role="system", content=system_prompt)]
        llm_messages.extend(
            ChatMessage(role=m.role, content=m.content) for m in history
        )

        response = await self._llm.chat(
            llm_messages, model=model, temperature=temperature
        )

        assistant_msg = await self._repo.add_message(
            conversation_id=conversation_id,
            user_id=user_id,
            role="assistant",
            content=response.content,
            metadata={
                "model": response.model,
                "usage": response.usage,
                "retrieved_memory_ids": retrieved_ids,
            },
        )

        # 异步投递记忆提取任务，不阻塞当前对话返回。
        # 记忆提取只喂用户原话；纯附件消息才退用附件前 2000 字，避免整份文件灌进记忆库
        if self._job_queue is not None:
            await self._job_queue.enqueue(
                "extract_memory",
                {
                    "user_id": str(user_id),
                    "conversation_id": str(conversation_id),
                    "user_message_id": str(user_msg.message_id),
                    "user_content": content if content.strip() else llm_content[:2000],
                    "assistant_content": response.content,
                },
            )

        return ChatTurnResult(
            conversation_id=conversation_id,
            user_message_id=user_msg.message_id,
            assistant_message_id=assistant_msg.message_id,
            reply=response.content,
            model=response.model,
            usage=response.usage,
            retrieved_memory_ids=retrieved_ids,
        )
