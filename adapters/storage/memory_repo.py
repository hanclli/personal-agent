"""记忆系统 PostgreSQL + pgvector 仓储与异步任务队列实现。"""
from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.domain.memory import (
    EpisodeItem,
    MemoryItem,
    MemoryStatus,
    MemoryType,
    ProfileItem,
    RetrievedMemory,
    SourceType,
)


def _format_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


def _row_to_memory(row) -> MemoryItem:
    return MemoryItem(
        memory_id=row.memory_id,
        user_id=row.user_id,
        memory_type=MemoryType(row.memory_type),
        topic=row.topic or "",
        content=row.content,
        source_type=SourceType(row.source_type),
        source_reference=row.source_reference or {},
        confidence=float(row.confidence),
        importance=float(row.importance),
        valid_from=row.valid_from,
        valid_until=row.valid_until,
        status=MemoryStatus(row.status),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SQLAlchemyMemoryRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _write_audit(
        self,
        *,
        user_id: UUID,
        entity_type: str,
        entity_id: UUID,
        operation: str,
        actor: str,
        before: dict | None,
        after: dict | None,
        reason: str = "",
    ) -> None:
        await self._session.execute(
            text(
                """
                INSERT INTO memory_audit_logs
                    (audit_id, user_id, entity_type, entity_id, operation, actor, before_snapshot, after_snapshot, reason)
                VALUES
                    (:audit_id, :user_id, :entity_type, :entity_id, :operation, :actor, CAST(:before AS jsonb), CAST(:after AS jsonb), :reason)
                """
            ),
            {
                "audit_id": uuid4(),
                "user_id": user_id,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "operation": operation,
                "actor": actor,
                "before": json.dumps(before, ensure_ascii=False, default=str) if before else None,
                "after": json.dumps(after, ensure_ascii=False, default=str) if after else None,
                "reason": reason,
            },
        )

    async def create_memory(
        self, item: MemoryItem, *, actor: str = "worker_extractor", reason: str = ""
    ) -> MemoryItem:
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                INSERT INTO memories
                    (memory_id, user_id, memory_type, topic, content, source_type, source_reference,
                     confidence, importance, valid_from, valid_until, status, created_at, updated_at)
                VALUES
                    (:memory_id, :user_id, :memory_type, :topic, :content, :source_type, CAST(:source_reference AS jsonb),
                     :confidence, :importance, :valid_from, :valid_until, :status, :now, :now)
                """
            ),
            {
                "memory_id": item.memory_id,
                "user_id": item.user_id,
                "memory_type": item.memory_type.value,
                "topic": item.topic[:128],
                "content": item.content,
                "source_type": item.source_type.value,
                "source_reference": json.dumps(item.source_reference, ensure_ascii=False, default=str),
                "confidence": item.confidence,
                "importance": item.importance,
                "valid_from": item.valid_from,
                "valid_until": item.valid_until,
                "status": item.status.value,
                "now": now,
            },
        )
        await self._write_audit(
            user_id=item.user_id,
            entity_type="memory",
            entity_id=item.memory_id,
            operation="create",
            actor=actor,
            before=None,
            after={"content": item.content, "source_type": item.source_type.value, "status": item.status.value},
            reason=reason,
        )
        await self._session.commit()
        item.created_at = now
        item.updated_at = now
        return item

    async def get_memory(self, memory_id: UUID) -> MemoryItem | None:
        res = await self._session.execute(
            text("SELECT * FROM memories WHERE memory_id = :mid"),
            {"mid": memory_id},
        )
        row = res.first()
        return _row_to_memory(row) if row else None

    async def list_memories(
        self,
        user_id: UUID,
        *,
        memory_type: str | None = None,
        status: str | None = None,
        source_type: str | None = None,
        limit: int = 50,
    ) -> list[MemoryItem]:
        clauses = ["user_id = :user_id"]
        params: dict = {"user_id": user_id, "limit": limit}
        if memory_type:
            clauses.append("memory_type = :memory_type")
            params["memory_type"] = memory_type
        if status:
            clauses.append("status = :status")
            params["status"] = status
        else:
            clauses.append("status <> 'deleted'")
        if source_type:
            clauses.append("source_type = :source_type")
            params["source_type"] = source_type

        sql = f"SELECT * FROM memories WHERE {' AND '.join(clauses)} ORDER BY valid_from DESC LIMIT :limit"
        res = await self._session.execute(text(sql), params)
        return [_row_to_memory(r) for r in res.fetchall()]

    async def update_memory(
        self,
        memory_id: UUID,
        *,
        content: str | None = None,
        topic: str | None = None,
        status: str | None = None,
        source_type: str | None = None,
        confidence: float | None = None,
        actor: str = "user",
        reason: str = "",
    ) -> MemoryItem | None:
        existing = await self.get_memory(memory_id)
        if existing is None:
            return None

        new_content = content if content is not None else existing.content
        new_topic = topic if topic is not None else existing.topic
        new_status = status if status is not None else existing.status.value
        new_source_type = source_type if source_type is not None else existing.source_type.value
        new_conf = confidence if confidence is not None else existing.confidence
        # 若用户将 inference 确认为 user_confirmed，同时将 memory_type 升级为 semantic 满足表约束
        new_type = existing.memory_type.value
        if new_type == "inference" and new_source_type != "ai_inference":
            new_type = "semantic"

        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                UPDATE memories
                SET content = :content, topic = :topic, status = :status,
                    source_type = :source_type, memory_type = :memory_type,
                    confidence = :confidence, updated_at = :now
                WHERE memory_id = :mid
                """
            ),
            {
                "content": new_content,
                "topic": new_topic,
                "status": new_status,
                "source_type": new_source_type,
                "memory_type": new_type,
                "confidence": new_conf,
                "now": now,
                "mid": memory_id,
            },
        )
        await self._write_audit(
            user_id=existing.user_id,
            entity_type="memory",
            entity_id=memory_id,
            operation="revise",
            actor=actor,
            before={"content": existing.content, "status": existing.status.value, "source_type": existing.source_type.value},
            after={"content": new_content, "status": new_status, "source_type": new_source_type},
            reason=reason,
        )
        await self._session.commit()
        return await self.get_memory(memory_id)

    async def delete_memory(
        self, memory_id: UUID, *, actor: str = "user", reason: str = ""
    ) -> bool:
        existing = await self.get_memory(memory_id)
        if existing is None:
            return False

        now = datetime.now(timezone.utc)
        # 软删除记忆正文状态，并物理清除关联向量索引，确保绝不再被检索召回
        await self._session.execute(
            text("UPDATE memories SET status = 'deleted', updated_at = :now WHERE memory_id = :mid"),
            {"now": now, "mid": memory_id},
        )
        await self._session.execute(
            text("DELETE FROM memory_embeddings WHERE memory_id = :mid"),
            {"mid": memory_id},
        )
        await self._write_audit(
            user_id=existing.user_id,
            entity_type="memory",
            entity_id=memory_id,
            operation="delete",
            actor=actor,
            before={"content": existing.content, "status": existing.status.value},
            after={"status": "deleted"},
            reason=reason,
        )
        await self._session.commit()
        return True

    async def save_embedding(
        self,
        memory_id: UUID,
        user_id: UUID,
        embedding_model: str,
        vector: list[float],
    ) -> None:
        vec_str = _format_pgvector(vector)
        await self._session.execute(
            text(
                """
                INSERT INTO memory_embeddings
                    (embedding_id, memory_id, user_id, embedding_model, dimensions, embedding)
                VALUES
                    (:eid, :mid, :uid, :model, :dims, CAST(:vec AS vector))
                ON CONFLICT (memory_id, embedding_model)
                DO UPDATE SET embedding = EXCLUDED.embedding, dimensions = EXCLUDED.dimensions
                """
            ),
            {
                "eid": uuid4(),
                "mid": memory_id,
                "uid": user_id,
                "model": embedding_model,
                "dims": len(vector),
                "vec": vec_str,
            },
        )
        await self._session.commit()

    async def hybrid_search(
        self,
        user_id: UUID,
        query_text: str,
        query_vector: list[float] | None,
        *,
        embedding_model: str = "",
        limit: int = 8,
        include_pending: bool = True,
    ) -> list[RetrievedMemory]:
        """PostgreSQL 全文/trgm + pgvector 向量混合检索 + 业务重排。

        综合权重：
        - 有向量时：0.55 * 语义相似度 + 0.25 * 关键词匹配 + 0.10 * 重要度 + 0.10 * 置信度
        - 无向量时：降级为纯关键词 + 重要度 + 置信度，确保 Embedding 服务不可用时检索仍可用。
        """
        statuses = "('active', 'pending_confirmation')" if include_pending else "('active')"
        if query_vector and embedding_model:
            vec_str = _format_pgvector(query_vector)
            sql = text(
                f"""
                SELECT m.*,
                       COALESCE(1.0 - (e.embedding <=> CAST(:qvec AS vector)), 0.0) AS sem_score,
                       GREATEST(
                           ts_rank(m.content_tsv, plainto_tsquery('simple', :qtext)),
                           similarity(m.content, :qtext)
                       ) AS kw_score
                FROM memories m
                LEFT JOIN memory_embeddings e
                    ON e.memory_id = m.memory_id AND e.embedding_model = :emodel
                WHERE m.user_id = :uid AND m.status IN {statuses}
                ORDER BY (
                    0.55 * COALESCE(1.0 - (e.embedding <=> CAST(:qvec AS vector)), 0.0)
                    + 0.25 * GREATEST(
                        ts_rank(m.content_tsv, plainto_tsquery('simple', :qtext)),
                        similarity(m.content, :qtext)
                    )
                    + 0.10 * m.importance
                    + 0.10 * m.confidence
                ) DESC
                LIMIT :limit
                """
            )
            res = await self._session.execute(
                sql,
                {
                    "uid": user_id,
                    "qtext": query_text,
                    "qvec": vec_str,
                    "emodel": embedding_model,
                    "limit": limit,
                },
            )
        else:
            sql = text(
                f"""
                SELECT m.*,
                       0.0 AS sem_score,
                       GREATEST(
                           ts_rank(m.content_tsv, plainto_tsquery('simple', :qtext)),
                           similarity(m.content, :qtext)
                       ) AS kw_score
                FROM memories m
                WHERE m.user_id = :uid AND m.status IN {statuses}
                ORDER BY (
                    0.70 * GREATEST(
                        ts_rank(m.content_tsv, plainto_tsquery('simple', :qtext)),
                        similarity(m.content, :qtext)
                    )
                    + 0.15 * m.importance
                    + 0.15 * m.confidence
                ) DESC
                LIMIT :limit
                """
            )
            res = await self._session.execute(
                sql, {"uid": user_id, "qtext": query_text, "limit": limit}
            )

        results: list[RetrievedMemory] = []
        for row in res.fetchall():
            sem = float(row.sem_score or 0.0)
            kw = float(row.kw_score or 0.0)
            mem = _row_to_memory(row)
            score = 0.55 * sem + 0.25 * kw + 0.10 * mem.importance + 0.10 * mem.confidence
            results.append(
                RetrievedMemory(
                    memory=mem, score=score, semantic_score=sem, keyword_score=kw
                )
            )
        return results

    async def create_episode(self, item: EpisodeItem) -> EpisodeItem:
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                INSERT INTO episodes
                    (episode_id, user_id, title, description, event_time, event_time_text,
                     topic, participants, source_message_ids, confidence, status, created_at, updated_at)
                VALUES
                    (:eid, :uid, :title, :desc, :etime, :etext,
                     :topic, CAST(:parts AS jsonb), CAST(:mids AS jsonb), :conf, :status, :now, :now)
                """
            ),
            {
                "eid": item.episode_id,
                "uid": item.user_id,
                "title": item.title[:256],
                "desc": item.description,
                "etime": item.event_time,
                "etext": item.event_time_text[:64],
                "topic": item.topic[:128],
                "parts": json.dumps(item.participants, ensure_ascii=False),
                "mids": json.dumps(item.source_message_ids, ensure_ascii=False),
                "conf": item.confidence,
                "status": item.status,
                "now": now,
            },
        )
        await self._session.commit()
        item.created_at = now
        return item

    async def list_episodes(self, user_id: UUID, limit: int = 50) -> list[EpisodeItem]:
        res = await self._session.execute(
            text(
                "SELECT * FROM episodes WHERE user_id = :uid AND status <> 'deleted' ORDER BY created_at DESC LIMIT :limit"
            ),
            {"uid": user_id, "limit": limit},
        )
        return [
            EpisodeItem(
                episode_id=r.episode_id,
                user_id=r.user_id,
                title=r.title,
                description=r.description,
                event_time=r.event_time,
                event_time_text=r.event_time_text or "",
                topic=r.topic or "",
                participants=r.participants or [],
                source_message_ids=r.source_message_ids or [],
                confidence=float(r.confidence),
                status=r.status,
                created_at=r.created_at,
            )
            for r in res.fetchall()
        ]

    async def upsert_profile_item(self, item: ProfileItem) -> ProfileItem:
        now = datetime.now(timezone.utc)
        res = await self._session.execute(
            text(
                """
                SELECT profile_item_id, source_memory_ids
                FROM user_profile_items
                WHERE user_id = :uid AND category = :cat AND item_key = :key AND status <> 'deleted'
                LIMIT 1
                """
            ),
            {"uid": item.user_id, "cat": item.category, "key": item.item_key},
        )
        row = res.first()
        if row:
            merged_ids = sorted(set((row.source_memory_ids or []) + item.source_memory_ids))
            await self._session.execute(
                text(
                    """
                    UPDATE user_profile_items
                    SET item_value = CAST(:val AS jsonb), source_type = :stype,
                        source_memory_ids = CAST(:mids AS jsonb), confidence = :conf, updated_at = :now
                    WHERE profile_item_id = :pid
                    """
                ),
                {
                    "val": json.dumps(item.item_value, ensure_ascii=False),
                    "stype": item.source_type.value,
                    "mids": json.dumps(merged_ids, ensure_ascii=False),
                    "conf": item.confidence,
                    "now": now,
                    "pid": row.profile_item_id,
                },
            )
            item.profile_item_id = row.profile_item_id
        else:
            await self._session.execute(
                text(
                    """
                    INSERT INTO user_profile_items
                        (profile_item_id, user_id, category, item_key, item_value, source_type,
                         source_memory_ids, confidence, status, created_at, updated_at)
                    VALUES
                        (:pid, :uid, :cat, :key, CAST(:val AS jsonb), :stype,
                         CAST(:mids AS jsonb), :conf, :status, :now, :now)
                    """
                ),
                {
                    "pid": item.profile_item_id,
                    "uid": item.user_id,
                    "cat": item.category,
                    "key": item.item_key,
                    "val": json.dumps(item.item_value, ensure_ascii=False),
                    "stype": item.source_type.value,
                    "mids": json.dumps(item.source_memory_ids, ensure_ascii=False),
                    "conf": item.confidence,
                    "status": item.status,
                    "now": now,
                },
            )
        await self._session.commit()
        item.updated_at = now
        return item

    async def list_profile_items(self, user_id: UUID) -> list[ProfileItem]:
        res = await self._session.execute(
            text(
                "SELECT * FROM user_profile_items WHERE user_id = :uid AND status <> 'deleted' ORDER BY category, item_key"
            ),
            {"uid": user_id},
        )
        return [
            ProfileItem(
                profile_item_id=r.profile_item_id,
                user_id=r.user_id,
                category=r.category,
                item_key=r.item_key,
                item_value=r.item_value,
                source_type=SourceType(r.source_type),
                source_memory_ids=r.source_memory_ids or [],
                confidence=float(r.confidence),
                status=r.status,
                updated_at=r.updated_at,
            )
            for r in res.fetchall()
        ]


class PostgresAsyncJobQueue:
    """基于 PostgreSQL FOR UPDATE SKIP LOCKED 的可靠异步任务队列（免 Redis）。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def enqueue(self, job_type: str, payload: dict) -> UUID:
        job_id = uuid4()
        await self._session.execute(
            text(
                """
                INSERT INTO async_jobs (job_id, job_type, payload, status)
                VALUES (:jid, :jtype, CAST(:payload AS jsonb), 'pending')
                """
            ),
            {
                "jid": job_id,
                "jtype": job_type,
                "payload": json.dumps(payload, ensure_ascii=False, default=str),
            },
        )
        await self._session.commit()
        return job_id

    async def claim_next(self) -> dict | None:
        res = await self._session.execute(
            text(
                """
                UPDATE async_jobs
                SET status = 'running', attempts = attempts + 1, updated_at = NOW()
                WHERE job_id = (
                    SELECT job_id FROM async_jobs
                    WHERE status = 'pending' AND run_after <= NOW()
                    ORDER BY created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                RETURNING job_id, job_type, payload, attempts, max_attempts
                """
            )
        )
        row = res.first()
        await self._session.commit()
        if row is None:
            return None
        return {
            "job_id": row.job_id,
            "job_type": row.job_type,
            "payload": row.payload,
            "attempts": row.attempts,
            "max_attempts": row.max_attempts,
        }

    async def complete(self, job_id: UUID) -> None:
        await self._session.execute(
            text("UPDATE async_jobs SET status = 'completed', updated_at = NOW() WHERE job_id = :jid"),
            {"jid": job_id},
        )
        await self._session.commit()

    async def fail(self, job_id: UUID, error: str) -> None:
        await self._session.execute(
            text(
                """
                UPDATE async_jobs
                SET status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'pending' END,
                    last_error = :err,
                    run_after = NOW() + INTERVAL '10 seconds',
                    updated_at = NOW()
                WHERE job_id = :jid
                """
            ),
            {"jid": job_id, "err": error[:1000]},
        )
        await self._session.commit()
