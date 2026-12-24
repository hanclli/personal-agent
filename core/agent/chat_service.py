"""多轮对话编排服务（Phase 2 + Phase 3 记忆检索与异步提取投递）。"""
from dataclasses import dataclass, field
import logging
from uuid import UUID

from core.context.builder import ContextBuilder
from core.ports.llm import ChatMessage, ChatModelProvider, EmbeddingProvider
from core.ports.memory import AsyncJobQueue, MemoryRepo
from core.ports.storage import ConversationRepo

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_PROMPT = (
    "你是一个长期陪伴用户的个人 AI Agent。"
    "请保持清晰、坦诚、有条理地回答；不要编造用户未曾提过的经历。"
)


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

    async def send_message(
        self,
        content: str,
        *,
        conversation_id: UUID | None = None,
        model: str | None = None,
        temperature: float | None = None,
    ) -> ChatTurnResult:
        user_id = await self._repo.ensure_default_user()

        if conversation_id is None:
            conv = await self._repo.create_conversation(
                user_id=user_id, title=content.strip()[:60]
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
            content=content,
        )

        # Phase 3: 混合检索相关长期记忆 + 画像，组装事实/推测分离的系统上下文
        retrieved_ids: list[str] = []
        system_prompt = self._system_prompt
        if self._memory_repo is not None:
            qvec: list[float] | None = None
            emodel = ""
            if self._embedding is not None:
                emodel = self._embedding.model_name
                try:
                    vecs = await self._embedding.embed([content])
                    qvec = vecs[0] if vecs else None
                except Exception as exc:
                    logger.warning("query embedding failed, degrading to keyword search: %s", type(exc).__name__)

            retrieved = await self._memory_repo.hybrid_search(
                user_id, content, qvec, embedding_model=emodel, limit=8
            )
            profile_items = await self._memory_repo.list_profile_items(user_id)
            retrieved_ids = [str(r.memory.memory_id) for r in retrieved]
            system_prompt = self._context_builder.build_system_prompt(
                retrieved, profile_items
            )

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

        # 异步投递记忆提取任务，不阻塞当前对话返回
        if self._job_queue is not None:
            await self._job_queue.enqueue(
                "extract_memory",
                {
                    "user_id": str(user_id),
                    "conversation_id": str(conversation_id),
                    "user_message_id": str(user_msg.message_id),
                    "user_content": content,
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
