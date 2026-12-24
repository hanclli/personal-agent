"""自我修改（Self-Edit）API：提交需求、查询任务状态（Phase 6 层次二）。"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.storage.memory_repo import PostgresAsyncJobQueue
from adapters.storage.selfedit_repo import SQLAlchemySelfEditRepo
from apps.api.deps import require_bearer_token
from infrastructure.database.session import get_db

router = APIRouter(
    prefix="/api/v1/selfedit",
    tags=["self-edit"],
    dependencies=[Depends(require_bearer_token)],
)


class ProposeRequest(BaseModel):
    request: str = Field(..., min_length=4, max_length=2000)


@router.post("/propose", status_code=202)
async def propose_selfedit(
    body: ProposeRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    repo = SQLAlchemySelfEditRepo(db)
    job_id = await repo.create_job(body.request)
    await PostgresAsyncJobQueue(db).enqueue(
        "selfedit_propose",
        {"selfedit_job_id": str(job_id), "request": body.request},
    )
    return {"job_id": str(job_id), "status": "pending"}


@router.get("/jobs/{job_id}")
async def get_selfedit_job(
    job_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    job = await SQLAlchemySelfEditRepo(db).get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Self-edit job not found")
    return job


@router.get("/jobs")
async def list_selfedit_jobs(db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await SQLAlchemySelfEditRepo(db).list_jobs(limit=20)
