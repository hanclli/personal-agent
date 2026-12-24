"""自修改任务记录仓储（selfedit_jobs）。"""
from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class SQLAlchemySelfEditRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_job(self, request_text: str) -> UUID:
        job_id = uuid4()
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                INSERT INTO selfedit_jobs (job_id, request, status, created_at, updated_at)
                VALUES (:jid, :req, 'pending', :now, :now)
                """
            ),
            {"jid": job_id, "req": request_text, "now": now},
        )
        await self._session.commit()
        return job_id

    async def get_job(self, job_id: UUID) -> dict | None:
        res = await self._session.execute(
            text("SELECT * FROM selfedit_jobs WHERE job_id = :jid"), {"jid": job_id}
        )
        row = res.first()
        if row is None:
            return None
        return {
            "job_id": str(row.job_id),
            "request": row.request,
            "branch": row.branch,
            "status": row.status,
            "summary": row.summary,
            "changed_files": row.changed_files or [],
            "test_log": row.test_log,
            "error": row.error,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    async def list_jobs(self, limit: int = 20) -> list[dict]:
        res = await self._session.execute(
            text("SELECT job_id FROM selfedit_jobs ORDER BY created_at DESC LIMIT :lim"),
            {"lim": limit},
        )
        out = []
        for r in res.fetchall():
            job = await self.get_job(r.job_id)
            if job:
                out.append(job)
        return out

    async def update_job(
        self,
        job_id: UUID,
        *,
        status: str,
        branch: str = "",
        summary: str = "",
        changed_files: list[str] | None = None,
        test_log: str = "",
        error: str = "",
    ) -> None:
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                UPDATE selfedit_jobs
                SET status = :st, branch = :br, summary = :sm,
                    changed_files = CAST(:cf AS jsonb), test_log = :tl,
                    error = :err, updated_at = :now
                WHERE job_id = :jid
                """
            ),
            {
                "st": status,
                "br": branch,
                "sm": summary,
                "cf": json.dumps(changed_files or [], ensure_ascii=False),
                "tl": test_log[-4000:],
                "err": error[:1000],
                "now": now,
                "jid": job_id,
            },
        )
        await self._session.commit()
