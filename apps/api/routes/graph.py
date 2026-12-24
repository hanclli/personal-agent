"""认知关系图谱与受控工具查询 API（Phase 6）。"""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.storage.conversation_repo import SQLAlchemyConversationRepo
from adapters.storage.relationship_repo import SQLAlchemyRelationshipRepo
from adapters.tools.registry import build_default_tool_registry
from apps.api.deps import require_bearer_token
from core.domain.evolution import RelationshipItem
from infrastructure.database.session import get_db

router = APIRouter(
    prefix="/api/v1",
    tags=["graph-and-tools"],
    dependencies=[Depends(require_bearer_token)],
)


class CreateRelationshipRequest(BaseModel):
    subject_type: str = Field(..., min_length=1, max_length=32)
    subject_id: str = Field(..., min_length=1, max_length=128)
    predicate: str = Field(..., min_length=1, max_length=64)
    object_type: str = Field(..., min_length=1, max_length=32)
    object_id: str = Field(..., min_length=1, max_length=128)
    attributes: dict = Field(default_factory=dict)
    source_memory_ids: list[str] = Field(default_factory=list)


@router.post("/graph/relationships", status_code=201)
async def create_relationship(
    body: CreateRelationshipRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    item = RelationshipItem(
        user_id=user_id,
        subject_type=body.subject_type,
        subject_id=body.subject_id,
        predicate=body.predicate,
        object_type=body.object_type,
        object_id=body.object_id,
        attributes=body.attributes,
        source_memory_ids=body.source_memory_ids,
    )
    saved = await SQLAlchemyRelationshipRepo(db).create_relationship(item)
    return {
        "relationship_id": str(saved.relationship_id),
        "subject": f"{saved.subject_type}:{saved.subject_id}",
        "predicate": saved.predicate,
        "object": f"{saved.object_type}:{saved.object_id}",
    }


@router.get("/graph/neighbors")
async def get_neighbors(
    entity_id: str = Query(..., min_length=1),
    depth: int = Query(default=1, ge=1, le=2),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    return await SQLAlchemyRelationshipRepo(db).list_neighbors(
        user_id, entity_id, depth=depth
    )


@router.get("/tools")
async def list_tools() -> list[dict]:
    return build_default_tool_registry().list_tools()
