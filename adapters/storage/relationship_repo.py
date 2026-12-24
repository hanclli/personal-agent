"""基于 PostgreSQL relationships 表的认知关系图谱仓储（Phase 6）。"""
from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.domain.evolution import RelationshipItem


class SQLAlchemyRelationshipRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_relationship(self, item: RelationshipItem) -> RelationshipItem:
        now = datetime.now(timezone.utc)
        await self._session.execute(
            text(
                """
                INSERT INTO relationships
                    (relationship_id, user_id, subject_type, subject_id, predicate,
                     object_type, object_id, attributes, source_memory_ids, status, created_at, updated_at)
                VALUES
                    (:rid, :uid, :stype, :sid, :pred,
                     :otype, :oid, CAST(:attrs AS jsonb), CAST(:mids AS jsonb), :status, :now, :now)
                """
            ),
            {
                "rid": item.relationship_id,
                "uid": item.user_id,
                "stype": item.subject_type[:32],
                "sid": item.subject_id[:128],
                "pred": item.predicate[:64],
                "otype": item.object_type[:32],
                "oid": item.object_id[:128],
                "attrs": json.dumps(item.attributes, ensure_ascii=False),
                "mids": json.dumps(item.source_memory_ids, ensure_ascii=False),
                "status": item.status,
                "now": now,
            },
        )
        await self._session.commit()
        return item

    async def list_neighbors(
        self, user_id: UUID, entity_id: str, *, depth: int = 1, limit: int = 50
    ) -> list[dict]:
        """按实体 ID 查询 1~2 跳关联关系（初期无需独立图数据库）。"""
        depth = max(1, min(2, depth))
        visited = {entity_id}
        frontier = {entity_id}
        edges: list[dict] = []
        seen_edge_ids: set[str] = set()

        for _ in range(depth):
            if not frontier:
                break
            next_frontier: set[str] = set()
            for eid in frontier:
                res = await self._session.execute(
                    text(
                        """
                        SELECT relationship_id, subject_type, subject_id, predicate,
                               object_type, object_id, attributes, source_memory_ids
                        FROM relationships
                        WHERE user_id = :uid AND status = 'active'
                          AND (subject_id = :eid OR object_id = :eid)
                        LIMIT :limit
                        """
                    ),
                    {"uid": user_id, "eid": eid, "limit": limit},
                )
                for r in res.fetchall():
                    rid = str(r.relationship_id)
                    if rid in seen_edge_ids:
                        continue
                    seen_edge_ids.add(rid)
                    edges.append(
                        {
                            "relationship_id": rid,
                            "subject": f"{r.subject_type}:{r.subject_id}",
                            "predicate": r.predicate,
                            "object": f"{r.object_type}:{r.object_id}",
                            "attributes": r.attributes or {},
                            "source_memory_ids": r.source_memory_ids or [],
                        }
                    )
                    for neighbor in (r.subject_id, r.object_id):
                        if neighbor not in visited:
                            visited.add(neighbor)
                            next_frontier.add(neighbor)
            frontier = next_frontier
        return edges[:limit]
