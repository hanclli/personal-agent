"""代码自审报告仓储（code_reviews）。"""
from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


def _serialize(row) -> dict:
    return {
        "review_id": str(row.review_id),
        "trigger": row.trigger,
        "status": row.status,
        "summary": row.summary or {},
        "findings": row.findings or [],
        "report_md": row.report_md or "",
        "error": row.error or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


class SQLAlchemySelfReviewRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_review(self, trigger: str = "manual") -> UUID:
        review_id = uuid4()
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                INSERT INTO code_reviews (review_id, trigger, status, created_at, updated_at)
                VALUES (:rid, :trig, 'pending', :now, :now)
                """
            ),
            {"rid": review_id, "trig": trigger, "now": now},
        )
        await self._session.commit()
        return review_id

    async def update_review(
        self,
        review_id: UUID,
        *,
        status: str,
        summary: dict | None = None,
        findings: list | None = None,
        report_md: str = "",
        error: str = "",
    ) -> None:
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                UPDATE code_reviews
                SET status = :st, summary = CAST(:sm AS jsonb), findings = CAST(:fn AS jsonb),
                    report_md = :md, error = :err, updated_at = :now
                WHERE review_id = :rid
                """
            ),
            {
                "st": status,
                "sm": json.dumps(summary or {}, ensure_ascii=False),
                "fn": json.dumps(findings or [], ensure_ascii=False),
                "md": report_md,
                "err": error[:1000],
                "now": now,
                "rid": review_id,
            },
        )
        await self._session.commit()

    async def get_review(self, review_id: UUID) -> dict | None:
        res = await self._session.execute(
            text("SELECT * FROM code_reviews WHERE review_id = :rid"), {"rid": review_id}
        )
        row = res.first()
        return _serialize(row) if row else None

    async def list_reviews(self, limit: int = 10) -> list[dict]:
        res = await self._session.execute(
            text("SELECT review_id FROM code_reviews ORDER BY created_at DESC LIMIT :lim"),
            {"lim": limit},
        )
        out = []
        for r in res.fetchall():
            item = await self.get_review(r.review_id)
            if item:
                out.append(item)
        return out

    async def get_latest(self) -> dict | None:
        res = await self._session.execute(
            text("SELECT review_id FROM code_reviews ORDER BY created_at DESC LIMIT 1")
        )
        row = res.first()
        return await self.get_review(row.review_id) if row else None

    async def latest_completed_at(self) -> datetime | None:
        res = await self._session.execute(
            text(
                "SELECT created_at FROM code_reviews WHERE status = 'completed' ORDER BY created_at DESC LIMIT 1"
            )
        )
        row = res.first()
        return row.created_at if row else None
