"""代码自审与咨询 API（Phase 7）。"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.storage.memory_repo import PostgresAsyncJobQueue
from adapters.storage.selfreview_repo import SQLAlchemySelfReviewRepo
from apps.api.deps import require_bearer_token
from apps.api.routes.chat import get_chat_provider
from core.ports.llm import ChatModelProvider
from adapters.llm.openai_compatible import LLMProviderError
from core.selfreview.reviewer import CodeReviewService
from infrastructure.database.session import get_db

router = APIRouter(
    prefix="/api/v1/selfreview",
    tags=["self-review"],
    dependencies=[Depends(require_bearer_token)],
)


class ConsultRequest(BaseModel):
    question: str = Field(..., min_length=4, max_length=2000)
    review_id: UUID | None = None


@router.post("/start", status_code=202)
async def start_review(db: AsyncSession = Depends(get_db)) -> dict:
    repo = SQLAlchemySelfReviewRepo(db)
    review_id = await repo.create_review(trigger="manual")
    await PostgresAsyncJobQueue(db).enqueue(
        "code_review", {"review_id": str(review_id)}
    )
    return {"review_id": str(review_id), "status": "pending"}


@router.get("/reviews/{review_id}")
async def get_review(
    review_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    review = await SQLAlchemySelfReviewRepo(db).get_review(review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    return review


@router.get("/reviews")
async def list_reviews(db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await SQLAlchemySelfReviewRepo(db).list_reviews(limit=10)


@router.post("/consult")
async def consult_review(
    body: ConsultRequest,
    db: AsyncSession = Depends(get_db),
    llm: ChatModelProvider = Depends(get_chat_provider),
) -> dict:
    repo = SQLAlchemySelfReviewRepo(db)
    review = None
    if body.review_id is not None:
        review = await repo.get_review(body.review_id)
    if review is None:
        review = await repo.get_latest()
    findings = (review or {}).get("findings") or []
    import os
    from pathlib import Path

    service = CodeReviewService(
        llm=llm, workspace_root=os.getenv("SELFEDIT_WORKSPACE") or ("/workspace" if Path("/workspace").exists() else "/app")
    )
    try:
        answer = await service.consult(body.question, findings)
    except LLMProviderError as exc:
        raise HTTPException(status_code=502, detail="LLM unavailable: %s" % exc) from exc
    return {
        "answer": answer,
        "review_id": (review or {}).get("review_id"),
        "findings_used": len(findings),
    }
