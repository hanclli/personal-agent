from sqlalchemy import text
"""认知演进、观点历史、用户确认与幂等记忆整理 API（Phase 4）。"""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.storage.conversation_repo import SQLAlchemyConversationRepo
from adapters.storage.evolution_repo import SQLAlchemyEvolutionRepo
from adapters.storage.memory_repo import SQLAlchemyMemoryRepo
from apps.api.deps import require_bearer_token
from apps.api.routes.chat import get_chat_provider
from core.evolution.tracker import EvolutionTracker
from core.memory.consolidator import MemoryConsolidator
from core.ports.llm import ChatModelProvider
from infrastructure.database.session import get_db

router = APIRouter(
    prefix="/api/v1",
    tags=["evolution"],
    dependencies=[Depends(require_bearer_token)],
)


class AnalyzeBeliefRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=128)
    statement: str = Field(..., min_length=1)
    source_memory_ids: list[str] = Field(default_factory=list)


@router.get("/beliefs")
async def list_beliefs(
    topic: str | None = None,
    include_superseded: bool = True,
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    items = await SQLAlchemyEvolutionRepo(db).list_beliefs(
        user_id, topic=topic, include_superseded=include_superseded
    )
    return [
        {
            "belief_id": str(b.belief_id),
            "topic": b.topic,
            "statement": b.statement,
            "status": b.status,
            "confidence": b.confidence,
            "valid_from": b.valid_from,
            "valid_until": b.valid_until,
        }
        for b in items
    ]


@router.post("/beliefs/analyze")
async def analyze_belief(
    body: AnalyzeBeliefRequest,
    db: AsyncSession = Depends(get_db),
    llm: ChatModelProvider = Depends(get_chat_provider),
) -> dict:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    tracker = EvolutionTracker(llm=llm, repo=SQLAlchemyEvolutionRepo(db))
    res = await tracker.record_or_evolve(
        user_id=user_id,
        topic=body.topic,
        statement=body.statement,
        source_memory_ids=body.source_memory_ids,
    )
    return {
        "action": res.action,
        "belief": (
            {
                "belief_id": str(res.belief.belief_id),
                "topic": res.belief.topic,
                "statement": res.belief.statement,
                "status": res.belief.status,
            }
            if res.belief
            else None
        ),
        "evolution": (
            {
                "evolution_id": str(res.evolution.evolution_id),
                "previous_statement": res.evolution.previous_statement,
                "current_statement": res.evolution.current_statement,
                "change_reason": res.evolution.change_reason,
                "status": res.evolution.status,
            }
            if res.evolution
            else None
        ),
    }


@router.get("/evolutions")
async def list_evolutions(
    topic: str | None = None, db: AsyncSession = Depends(get_db)
) -> list[dict]:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    items = await SQLAlchemyEvolutionRepo(db).list_evolutions(user_id, topic=topic)
    return [
        {
            "evolution_id": str(e.evolution_id),
            "topic": e.topic,
            "previous_belief_id": str(e.previous_belief_id),
            "current_belief_id": str(e.current_belief_id),
            "previous_statement": e.previous_statement,
            "current_statement": e.current_statement,
            "change_reason": e.change_reason,
            "status": e.status,
            "occurred_at": e.occurred_at,
        }
        for e in items
    ]


@router.post("/evolutions/{evolution_id}/confirm")
async def confirm_evolution(
    evolution_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    updated = await SQLAlchemyEvolutionRepo(db).set_evolution_status(
        evolution_id, "active"
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Evolution not found")
    return {"evolution_id": str(updated.evolution_id), "status": updated.status}


@router.post("/evolutions/{evolution_id}/reject")
async def reject_evolution(
    evolution_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    updated = await SQLAlchemyEvolutionRepo(db).set_evolution_status(
        evolution_id, "rejected"
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Evolution not found")
    return {"evolution_id": str(updated.evolution_id), "status": updated.status}


@router.post("/consolidate")
async def trigger_consolidation(
    hours: int = 24, db: AsyncSession = Depends(get_db)
) -> dict:
    user_id = await SQLAlchemyConversationRepo(db).ensure_default_user()
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    ws = now - timedelta(hours=hours)
    consolidator = MemoryConsolidator(
        memory_repo=SQLAlchemyMemoryRepo(db),
        evolution_repo=SQLAlchemyEvolutionRepo(db),
    )
    res = await consolidator.consolidate_window(
        user_id=user_id, window_start=ws, window_end=now
    )
    return {
        "skipped": res.skipped,
        "input_hash": res.input_hash,
        "memories_scanned": res.memories_scanned,
        "summary": res.summary,
    }


@router.delete("/evolutions/{evolution_id}")
async def delete_evolution(
    evolution_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(
        text("DELETE FROM cognitive_evolutions WHERE evolution_id = :id"),
        {"id": evolution_id},
    )
    await db.commit()
    if (res.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail="Evolution not found")
    return {"deleted": True, "evolution_id": str(evolution_id)}


@router.delete("/beliefs/{belief_id}")
async def delete_belief(
    belief_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    res = await db.execute(
        text("DELETE FROM beliefs WHERE belief_id = :id"),
        {"id": belief_id},
    )
    await db.commit()
    if (res.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail="Belief not found")
    return {"deleted": True, "belief_id": str(belief_id)}
