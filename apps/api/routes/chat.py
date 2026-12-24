"""对话与会话管理 API 路由（全部受 Bearer Token 保护）。"""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.llm.factory import build_chat_provider, build_embedding_provider
from adapters.llm.openai_compatible import LLMProviderError
from adapters.storage.conversation_repo import SQLAlchemyConversationRepo
from adapters.storage.memory_repo import PostgresAsyncJobQueue, SQLAlchemyMemoryRepo
from apps.api.deps import require_bearer_token
from core.agent.chat_service import ChatService, ConversationNotFoundError
from core.ports.llm import ChatModelProvider, EmbeddingProvider
from infrastructure.config.models_config import load_models_config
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


class ChatRequest(BaseModel):
    conversation_id: UUID | None = None
    content: str = Field(..., min_length=1)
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
                }
                if cfg.chat.fallback
                else None
            ),
        },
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
    try:
        result = await service.send_message(
            body.content,
            conversation_id=body.conversation_id,
            model=body.model,
            temperature=body.temperature,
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
