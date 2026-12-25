"""对话与会话管理 API 路由（全部受 Bearer Token 保护）。"""
import json
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.llm.factory import build_chat_provider, build_embedding_provider
from adapters.llm.openai_compatible import LLMProviderError, OpenAICompatibleChatProvider, _is_arrearage_error, get_llm_runtime_status, set_llm_runtime_status
from adapters.storage.conversation_repo import SQLAlchemyConversationRepo
from adapters.storage.memory_repo import PostgresAsyncJobQueue, SQLAlchemyMemoryRepo
from apps.api.deps import require_bearer_token
from core.agent.chat_service import ChatAttachment, ChatService, ConversationNotFoundError
from core.skills.loader import discover_skills
from core.ports.llm import ChatMessage, ChatModelProvider, EmbeddingProvider
from infrastructure.config.models_config import load_models_config, save_models_config
from infrastructure.config.settings import get_settings
from infrastructure.database.session import get_db

router = APIRouter(
    prefix="/api/v1",
    tags=["chat"],
    dependencies=[Depends(require_bearer_token)],
)


def get_chat_provider() -> ChatModelProvider:
    models_cfg = load_models_config()
    return build_chat_provider(models_cfg, api_key=get_settings().llm_api_key)


def get_embedding_provider() -> EmbeddingProvider | None:
    models_cfg = load_models_config()
    settings = get_settings()
    key = settings.embedding_api_key or settings.llm_api_key
    return build_embedding_provider(models_cfg, api_key=key)


class CreateConversationRequest(BaseModel):
    title: str = Field(default="", max_length=256)
    metadata: dict = Field(default_factory=dict)


class ConversationResponse(BaseModel):
    conversation_id: UUID
    title: str
    metadata: dict
    created_at: datetime | None = None
    updated_at: datetime | None = None


class MessageResponse(BaseModel):
    message_id: UUID
    conversation_id: UUID
    role: str
    content: str
    metadata: dict
    created_at: datetime | None = None


class AttachmentInput(BaseModel):
    """随消息上传的文本附件：前端已读取并截断文本，这里再做一次长度兜底。"""

    name: str = Field(..., min_length=1, max_length=255)
    text: str = Field(default="", max_length=20000)
    image_data_url: str = Field(default="", max_length=8_000_000)


class ChatRequest(BaseModel):
    conversation_id: UUID | None = None
    # content 与 attachments 至少有一项：纯附件时 content 可为空（路由内再校验）
    content: str = Field(default="")
    attachments: list[AttachmentInput] = Field(default_factory=list, max_length=5)
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)


class ChatResponseBody(BaseModel):
    conversation_id: UUID
    user_message_id: UUID
    assistant_message_id: UUID
    reply: str
    model: str
    usage: dict
    retrieved_memory_ids: list[str] = Field(default_factory=list)


@router.get("/models")
async def get_models_info() -> dict:
    cfg = load_models_config()
    return {
        "chat": {
            "primary": {
                "provider": cfg.chat.primary.provider,
                "base_url": cfg.chat.primary.base_url,
                "model": cfg.chat.primary.model,
            },
            "fallback": (
                {
                    "provider": cfg.chat.fallback.provider,
                    "base_url": cfg.chat.fallback.base_url,
                    "model": cfg.chat.fallback.model,
                    "enabled": cfg.chat.fallback.enabled,
                }
                if cfg.chat.fallback
                else None
            ),
        },
        "runtime_status": get_llm_runtime_status(),
        "embedding": (
            {
                "provider": cfg.embedding.active.provider,
                "model": cfg.embedding.active.model,
                "dimensions": cfg.embedding.active.dimensions,
            }
            if cfg.embedding
            else None
        ),
    }




class UpdateModelsConfigRequest(BaseModel):
    primary_model: str | None = Field(default=None, min_length=1, max_length=128)
    fallback_enabled: bool | None = None


@router.post("/models/config")
async def update_models_config(body: UpdateModelsConfigRequest) -> dict:
    """动态更新云端主模型名或开关本地 Ollama 降级，并持久化到 config/models.yaml。"""
    cfg = load_models_config()
    if body.primary_model is not None:
        cfg.chat.primary.model = body.primary_model.strip()
    if body.fallback_enabled is not None and cfg.chat.fallback is not None:
        cfg.chat.fallback.enabled = body.fallback_enabled
    if body.primary_model is not None:
        # 主模型一换必须重新检测：立刻清掉旧的已验证状态，避免页面冒充已连接、等真正调用失败才翻本地
        set_llm_runtime_status(
            verified=False, active_model="", using_fallback=False, arrearage=False, primary_ok=True, last_error=""
        )
    save_models_config(cfg)
    return await get_models_info()


@router.post("/models/probe")
async def probe_primary_model() -> dict:
    """直连测试云端主模型是否恢复可用（不走本地降级），续费后可一键刷新状态。"""
    cfg = load_models_config()
    primary = OpenAICompatibleChatProvider(
        cfg.chat.primary, api_key=get_settings().llm_api_key
    )
    try:
        resp = await primary.chat(
            [ChatMessage(role="user", content="ping")],
            temperature=0.0,
            timeout=15.0,
        )
        status = set_llm_runtime_status(
            primary_ok=True,
            verified=True,
            using_fallback=False,
            arrearage=False,
            active_model=resp.model,
            last_error="",
        )
        return {"ok": True, "model": resp.model, "runtime_status": status}
    except Exception as exc:
        status = set_llm_runtime_status(
            primary_ok=False,
            verified=True,
            arrearage=_is_arrearage_error(exc),
            last_error=str(exc)[:300],
        )
        return {"ok": False, "error": str(exc)[:300], "runtime_status": status}


@router.post("/conversations", response_model=ConversationResponse, status_code=201)
async def create_conversation(
    body: CreateConversationRequest,
    db: AsyncSession = Depends(get_db),
) -> ConversationResponse:
    repo = SQLAlchemyConversationRepo(db)
    user_id = await repo.ensure_default_user()
    conv = await repo.create_conversation(
        user_id=user_id, title=body.title, metadata=body.metadata
    )
    return ConversationResponse(
        conversation_id=conv.conversation_id,
        title=conv.title,
        metadata=conv.metadata,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
    )


@router.get("/conversations", response_model=list[ConversationResponse])
async def list_conversations(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> list[ConversationResponse]:
    repo = SQLAlchemyConversationRepo(db)
    user_id = await repo.ensure_default_user()
    items = await repo.list_conversations(user_id=user_id, limit=limit, offset=offset)
    return [
        ConversationResponse(
            conversation_id=c.conversation_id,
            title=c.title,
            metadata=c.metadata,
            created_at=c.created_at,
            updated_at=c.updated_at,
        )
        for c in items
    ]


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageResponse],
)
async def list_messages(
    conversation_id: UUID,
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[MessageResponse]:
    repo = SQLAlchemyConversationRepo(db)
    conv = await repo.get_conversation(conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    msgs = await repo.list_messages(conversation_id=conversation_id, limit=limit)
    return [
        MessageResponse(
            message_id=m.message_id,
            conversation_id=m.conversation_id,
            role=m.role,
            content=m.content,
            metadata=m.metadata,
            created_at=m.created_at,
        )
        for m in msgs
    ]


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """删除会话及其全部消息；会话不存在返回 404。"""
    repo = SQLAlchemyConversationRepo(db)
    deleted = await repo.delete_conversation(conversation_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"deleted": True, "conversation_id": str(conversation_id)}


@router.post("/chat/stream")
async def chat_stream_endpoint(
    body: ChatRequest,
    db: AsyncSession = Depends(get_db),
    llm: ChatModelProvider = Depends(get_chat_provider),
    embedding: EmbeddingProvider | None = Depends(get_embedding_provider),
):
    """SSE 流式对话：meta/delta/done 事件逐个下发，出错时以下发 error 事件收尾不断流。"""
    if not body.content.strip() and not body.attachments:
        raise HTTPException(status_code=422, detail="content or attachments required")
    service = ChatService(
        repo=SQLAlchemyConversationRepo(db),
        llm=llm,
        memory_repo=SQLAlchemyMemoryRepo(db),
        embedding_provider=embedding,
        job_queue=PostgresAsyncJobQueue(db),
    )

    async def gen():
        try:
            async for event in service.send_message_stream(
                body.content,
                conversation_id=body.conversation_id,
                model=body.model,
                temperature=body.temperature,
                attachments=[
                    ChatAttachment(name=a.name, text=a.text, image_data_url=a.image_data_url) for a in body.attachments
                ],
            ):
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
        except ConversationNotFoundError as exc:
            yield "data: " + json.dumps({"type": "error", "status": 404, "message": str(exc)}, ensure_ascii=False) + "\n\n"
        except LLMProviderError as exc:
            yield "data: " + json.dumps({"type": "error", "status": 502, "message": str(exc)}, ensure_ascii=False) + "\n\n"
        except Exception as exc:
            yield "data: " + json.dumps({"type": "error", "status": 500, "message": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat", response_model=ChatResponseBody)
async def chat(
    body: ChatRequest,
    db: AsyncSession = Depends(get_db),
    llm: ChatModelProvider = Depends(get_chat_provider),
    embedding: EmbeddingProvider | None = Depends(get_embedding_provider),
) -> ChatResponseBody:
    conv_repo = SQLAlchemyConversationRepo(db)
    mem_repo = SQLAlchemyMemoryRepo(db)
    job_queue = PostgresAsyncJobQueue(db)
    service = ChatService(
        repo=conv_repo,
        llm=llm,
        memory_repo=mem_repo,
        embedding_provider=embedding,
        job_queue=job_queue,
    )
    if not body.content.strip() and not body.attachments:
        raise HTTPException(status_code=422, detail="content or attachments required")
    try:
        result = await service.send_message(
            body.content,
            conversation_id=body.conversation_id,
            model=body.model,
            temperature=body.temperature,
            attachments=[
                ChatAttachment(name=a.name, text=a.text, image_data_url=a.image_data_url) for a in body.attachments
            ],
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LLMProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return ChatResponseBody(
        conversation_id=result.conversation_id,
        user_message_id=result.user_message_id,
        assistant_message_id=result.assistant_message_id,
        reply=result.reply,
        model=result.model,
        usage=result.usage,
        retrieved_memory_ids=result.retrieved_memory_ids,
    )


@router.get("/skills")
async def list_installed_skills() -> list[dict]:
    """返回当前 Personal Agent 已安装的技能清单。"""
    return [
        {
            "name": s.name,
            "display_name": s.display_name,
            "version": s.version,
            "description": s.description,
            "path": s.path,
        }
        for s in discover_skills()
    ]
