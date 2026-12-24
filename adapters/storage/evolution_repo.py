"""认知演进与幂等整理 PostgreSQL 仓储实现。"""
from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.domain.evolution import BeliefItem, CognitiveEvolutionItem


def _row_to_belief(r) -> BeliefItem:
    return BeliefItem(
        belief_id=r.belief_id,
        user_id=r.user_id,
        topic=r.topic,
        statement=r.statement,
        source_type=r.source_type,
        source_memory_ids=r.source_memory_ids or [],
        confidence=float(r.confidence),
        valid_from=r.valid_from,
        valid_until=r.valid_until,
        status=r.status,
        created_at=r.created_at,
    )


class SQLAlchemyEvolutionRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_belief(self, item: BeliefItem) -> BeliefItem:
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                INSERT INTO beliefs
                    (belief_id, user_id, topic, statement, source_type, source_memory_ids,
                     confidence, valid_from, valid_until, status, created_at, updated_at)
                VALUES
                    (:bid, :uid, :topic, :stmt, :stype, CAST(:mids AS jsonb),
                     :conf, :vfrom, :vuntil, :status, :now, :now)
                """
            ),
            {
                "bid": item.belief_id,
                "uid": item.user_id,
                "topic": item.topic[:128],
                "stmt": item.statement,
                "stype": item.source_type,
                "mids": json.dumps(item.source_memory_ids, ensure_ascii=False),
                "conf": item.confidence,
                "vfrom": item.valid_from,
                "vuntil": item.valid_until,
                "status": item.status,
                "now": now,
            },
        )
        await self._session.commit()
        item.created_at = now
        return item

    async def list_beliefs(
        self,
        user_id: UUID,
        *,
        topic: str | None = None,
        include_superseded: bool = True,
        limit: int = 50,
    ) -> list[BeliefItem]:
        clauses = ["user_id = :uid", "status <> 'deleted'"]
        params: dict = {"uid": user_id, "limit": limit}
        if topic:
            clauses.append("topic = :topic")
            params["topic"] = topic
        if not include_superseded:
            clauses.append("status = 'active'")
        sql = f"SELECT * FROM beliefs WHERE {' AND '.join(clauses)} ORDER BY valid_from DESC LIMIT :limit"
        res = await self._session.execute(text(sql), params)
        return [_row_to_belief(r) for r in res.fetchall()]

    async def supersede_belief(
        self,
        old_belief_id: UUID,
        new_belief: BeliefItem,
        *,
        change_reason: str,
        source_memory_ids: list[str] | None = None,
        confidence: float = 0.8,
    ) -> tuple[BeliefItem, CognitiveEvolutionItem]:
        """保留旧观点历史（置为 superseded + valid_until），新建观点并记录演进。"""
        now = datetime.now(timezone.utc)
        old_res = await self._session.execute(
            text("SELECT statement FROM beliefs WHERE belief_id = :bid"),
            {"bid": old_belief_id},
        )
        old_row = old_res.first()
        old_stmt = old_row.statement if old_row else ""

        await self._session.execute(
            text(
                "UPDATE beliefs SET status = 'superseded', valid_until = :now, updated_at = :now WHERE belief_id = :bid"
            ),
            {"now": now, "bid": old_belief_id},
        )
        await self._session.execute(
            text(
                """
                INSERT INTO beliefs
                    (belief_id, user_id, topic, statement, source_type, source_memory_ids,
                     confidence, valid_from, valid_until, status, created_at, updated_at)
                VALUES
                    (:bid, :uid, :topic, :stmt, :stype, CAST(:mids AS jsonb),
                     :conf, :vfrom, NULL, :status, :now, :now)
                """
            ),
            {
                "bid": new_belief.belief_id,
                "uid": new_belief.user_id,
                "topic": new_belief.topic[:128],
                "stmt": new_belief.statement,
                "stype": new_belief.source_type,
                "mids": json.dumps(new_belief.source_memory_ids, ensure_ascii=False),
                "conf": new_belief.confidence,
                "vfrom": new_belief.valid_from,
                "status": new_belief.status,
                "now": now,
            },
        )
        evo = CognitiveEvolutionItem(
            user_id=new_belief.user_id,
            topic=new_belief.topic,
            previous_belief_id=old_belief_id,
            current_belief_id=new_belief.belief_id,
            change_reason=change_reason,
            source_memory_ids=source_memory_ids or [],
            confidence=confidence,
            status="pending_confirmation",
            occurred_at=now,
            previous_statement=old_stmt,
            current_statement=new_belief.statement,
        )
        await self._session.execute(
            text(
                """
                INSERT INTO cognitive_evolutions
                    (evolution_id, user_id, topic, previous_belief_id, current_belief_id,
                     change_reason, source_memory_ids, confidence, status, occurred_at, created_at)
                VALUES
                    (:eid, :uid, :topic, :prev_id, :curr_id,
                     :reason, CAST(:mids AS jsonb), :conf, :status, :now, :now)
                """
            ),
            {
                "eid": evo.evolution_id,
                "uid": evo.user_id,
                "topic": evo.topic[:128],
                "prev_id": evo.previous_belief_id,
                "curr_id": evo.current_belief_id,
                "reason": evo.change_reason,
                "mids": json.dumps(evo.source_memory_ids, ensure_ascii=False),
                "conf": evo.confidence,
                "status": evo.status,
                "now": now,
            },
        )
        await self._session.commit()
        return new_belief, evo

    async def list_evolutions(
        self, user_id: UUID, *, topic: str | None = None, limit: int = 50
    ) -> list[CognitiveEvolutionItem]:
        clauses = ["e.user_id = :uid"]
        params: dict = {"uid": user_id, "limit": limit}
        if topic:
            clauses.append("e.topic = :topic")
            params["topic"] = topic
        sql = f"""
            SELECT e.*, pb.statement AS prev_stmt, cb.statement AS curr_stmt
            FROM cognitive_evolutions e
            JOIN beliefs pb ON pb.belief_id = e.previous_belief_id
            JOIN beliefs cb ON cb.belief_id = e.current_belief_id
            WHERE {' AND '.join(clauses)}
            ORDER BY e.occurred_at DESC
            LIMIT :limit
        """
        res = await self._session.execute(text(sql), params)
        return [
            CognitiveEvolutionItem(
                evolution_id=r.evolution_id,
                user_id=r.user_id,
                topic=r.topic,
                previous_belief_id=r.previous_belief_id,
                current_belief_id=r.current_belief_id,
                change_reason=r.change_reason,
                source_memory_ids=r.source_memory_ids or [],
                confidence=float(r.confidence),
                status=r.status,
                occurred_at=r.occurred_at,
                previous_statement=r.prev_stmt,
                current_statement=r.curr_stmt,
            )
            for r in res.fetchall()
        ]

    async def set_evolution_status(
        self, evolution_id: UUID, status: str
    ) -> CognitiveEvolutionItem | None:
        await self._session.execute(
            text("UPDATE cognitive_evolutions SET status = :st WHERE evolution_id = :eid"),
            {"st": status, "eid": evolution_id},
        )
        await self._session.commit()
        res = await self._session.execute(
            text(
                """
                SELECT e.*, pb.statement AS prev_stmt, cb.statement AS curr_stmt
                FROM cognitive_evolutions e
                JOIN beliefs pb ON pb.belief_id = e.previous_belief_id
                JOIN beliefs cb ON cb.belief_id = e.current_belief_id
                WHERE e.evolution_id = :eid
                """
            ),
            {"eid": evolution_id},
        )
        r = res.first()
        if r is None:
            return None
        return CognitiveEvolutionItem(
            evolution_id=r.evolution_id,
            user_id=r.user_id,
            topic=r.topic,
            previous_belief_id=r.previous_belief_id,
            current_belief_id=r.current_belief_id,
            change_reason=r.change_reason,
            source_memory_ids=r.source_memory_ids or [],
            confidence=float(r.confidence),
            status=r.status,
            occurred_at=r.occurred_at,
            previous_statement=r.prev_stmt,
            current_statement=r.curr_stmt,
        )

    async def has_consolidation_run(
        self, user_id: UUID, window_start: datetime, window_end: datetime, input_hash: str
    ) -> bool:
        res = await self._session.execute(
            text(
                """
                SELECT 1 FROM consolidation_runs
                WHERE user_id = :uid AND window_start = :ws AND window_end = :we AND input_hash = :ih
                LIMIT 1
                """
            ),
            {"uid": user_id, "ws": window_start, "we": window_end, "ih": input_hash},
        )
        return res.first() is not None

    async def record_consolidation_run(
        self,
        user_id: UUID,
        window_start: datetime,
        window_end: datetime,
        input_hash: str,
        summary: dict,
    ) -> UUID:
        run_id = uuid4()
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                INSERT INTO consolidation_runs
                    (run_id, user_id, window_start, window_end, input_hash, status, summary, created_at, finished_at)
                VALUES
                    (:rid, :uid, :ws, :we, :ih, 'completed', CAST(:summary AS jsonb), :now, :now)
                ON CONFLICT (user_id, window_start, window_end, input_hash) DO NOTHING
                """
            ),
            {
                "rid": run_id,
                "uid": user_id,
                "ws": window_start,
                "we": window_end,
                "ih": input_hash,
                "summary": json.dumps(summary, ensure_ascii=False, default=str),
                "now": now,
            },
        )
        await self._session.commit()
        return run_id
