import json
from sqlalchemy import text
"""记忆管理、经历查询、用户画像与个人数据导出 API（Phase 3）。"""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.storage.conversation_repo import SQLAlchemyConversationRepo
from adapters.storage.memory_repo import SQLAlchemyMemoryRepo
from apps.api.deps import require_bearer_token
from apps.api.routes.chat import get_embedding_provider
from core.ports.llm import EmbeddingProvider
from infrastructure.database.session import get_db

router = APIRouter(
    prefix="/api/v1",
    tags=["memory"],
    dependencies=[Depends(require_bearer_token)],
)


class MemoryResponse(BaseModel):
    memory_id: UUID
    memory_type: str
    topic: str
    content: str
    source_type: str
    source_reference: dict
    confidence: float
    importance: float
    status: str
    valid_from: datetime | None = None
    created_at: datetime | None = None


class UpdateMemoryRequest(BaseModel):
    content: str | None = None
    topic: str | None = None
    status: str | None = Field(
        default=None, pattern="^(active|pending_confirmation|superseded|disputed)$"
    )
    source_type: str | None = Field(
        default=None, pattern="^(user_fact|user_subjective|ai_inference|user_confirmed)$"
    )
    reason: str = ""


def _serialize_memory(m) -> MemoryResponse:
    return MemoryResponse(
        memory_id=m.memory_id,
        memory_type=m.memory_type.value,
        topic=m.topic,
        content=m.content,
        source_type=m.source_type.value,
        source_reference=m.source_reference,
        confidence=m.confidence,
        importance=m.importance,
        status=m.status.value,
        valid_from=m.valid_from,
        created_at=m.created_at,
    )


@router.get("/memories", response_model=list[MemoryResponse])
async def list_memories(
    memory_type: str | None = None,
    status: str | None = None,
    source_type: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[MemoryResponse]:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    items = await SQLAlchemyMemoryRepo(db).list_memories(
        user_id,
        memory_type=memory_type,
        status=status,
        source_type=source_type,
        limit=limit,
    )
    return [_serialize_memory(m) for m in items]


@router.get("/memories/search")
async def search_memories(
    q: str = Query(..., min_length=1),
    limit: int = Query(default=8, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    embedding: EmbeddingProvider | None = Depends(get_embedding_provider),
) -> list[dict]:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    qvec = None
    emodel = ""
    if embedding is not None:
        emodel = embedding.model_name
        try:
            vecs = await embedding.embed([q])
            qvec = vecs[0] if vecs else None
        except Exception:
            qvec = None
    hits = await SQLAlchemyMemoryRepo(db).hybrid_search(
        user_id, q, qvec, embedding_model=emodel, limit=limit
    )
    return [
        {
            "score": round(h.score, 4),
            "semantic_score": round(h.semantic_score, 4),
            "keyword_score": round(h.keyword_score, 4),
            "memory": _serialize_memory(h.memory).model_dump(),
        }
        for h in hits
    ]


@router.patch("/memories/{memory_id}", response_model=MemoryResponse)
async def update_memory(
    memory_id: UUID,
    body: UpdateMemoryRequest,
    db: AsyncSession = Depends(get_db),
) -> MemoryResponse:
    updated = await SQLAlchemyMemoryRepo(db).update_memory(
        memory_id,
        content=body.content,
        topic=body.topic,
        status=body.status,
        source_type=body.source_type,
        actor="user",
        reason=body.reason or "user correction/confirmation",
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return _serialize_memory(updated)


@router.delete("/memories/{memory_id}")
async def delete_memory(
    memory_id: UUID,
    reason: str = "",
    db: AsyncSession = Depends(get_db),
) -> dict:
    ok = await SQLAlchemyMemoryRepo(db).delete_memory(
        memory_id, actor="user", reason=reason or "user deletion"
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"deleted": True, "memory_id": str(memory_id)}


@router.get("/episodes")
async def list_episodes(
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    eps = await SQLAlchemyMemoryRepo(db).list_episodes(user_id, limit=limit)
    return [
        {
            "episode_id": str(e.episode_id),
            "title": e.title,
            "description": e.description,
            "topic": e.topic,
            "event_time_text": e.event_time_text,
            "participants": e.participants,
            "source_message_ids": e.source_message_ids,
            "status": e.status,
        }
        for e in eps
    ]


@router.get("/profile")
async def get_profile(db: AsyncSession = Depends(get_db)) -> list[dict]:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    items = await SQLAlchemyMemoryRepo(db).list_profile_items(user_id)
    return [
        {
            "profile_item_id": str(p.profile_item_id),
            "category": p.category,
            "item_key": p.item_key,
            "item_value": p.item_value,
            "source_type": p.source_type.value,
            "source_memory_ids": p.source_memory_ids,
            "confidence": p.confidence,
            "status": p.status,
        }
        for p in items
    ]


@router.get("/export")
async def export_user_data(db: AsyncSession = Depends(get_db)) -> dict:
    """导出用户全部记忆、经历与画像（满足数据主权与可迁移要求）。"""
    conv_repo = SQLAlchemyConversationRepo(db)
    mem_repo = SQLAlchemyMemoryRepo(db)
    user_id = await conv_repo.ensure_default_user()
    memories = await mem_repo.list_memories(user_id, limit=1000)
    episodes = await mem_repo.list_episodes(user_id, limit=500)
    profile = await mem_repo.list_profile_items(user_id)
    return {
        "user_id": str(user_id),
        "memories": [_serialize_memory(m).model_dump() for m in memories],
        "episodes": [
            {"episode_id": str(e.episode_id), "title": e.title, "description": e.description, "topic": e.topic}
            for e in episodes
        ],
        "profile": [
            {"category": p.category, "item_key": p.item_key, "item_value": p.item_value, "source_memory_ids": p.source_memory_ids}
            for p in profile
        ],
    }


class UpdateProfileItemRequest(BaseModel):
    value_json: object


@router.put("/profile/{item_id}")
async def update_profile_item(
    item_id: UUID,
    body: UpdateProfileItemRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(
        text(
            "UPDATE user_profile_items "
            "SET value_json = CAST(:val AS jsonb), source_type = 'user_confirmed', updated_at = NOW() "
            "WHERE item_id = :id"
        ),
        {"id": item_id, "val": json.dumps(body.value_json, ensure_ascii=False)},
    )
    await db.commit()
    if (res.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail="Profile item not found")
    return {"updated": True, "item_id": str(item_id), "value_json": body.value_json}


@router.delete("/profile/{item_id}")
async def delete_profile_item(
    item_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(
        text("DELETE FROM user_profile_items WHERE item_id = :id"),
        {"id": item_id},
    )
    await db.commit()
    if (res.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail="Profile item not found")
    return {"deleted": True, "item_id": str(item_id)}
