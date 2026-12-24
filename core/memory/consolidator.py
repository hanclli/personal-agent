"""幂等记忆整理器（Memory Consolidation，Phase 4）。

按时间窗口与输入指纹（input_hash）保证幂等：同一窗口重复执行时直接跳过，
不会产生重复记忆或重复演进记录。
"""
from dataclasses import dataclass
from datetime import datetime
import hashlib
from uuid import UUID

from core.ports.evolution import EvolutionRepo
from core.ports.memory import MemoryRepo


@dataclass
class ConsolidationResult:
    skipped: bool
    input_hash: str
    memories_scanned: int
    summary: dict


class MemoryConsolidator:
    def __init__(self, memory_repo: MemoryRepo, evolution_repo: EvolutionRepo) -> None:
        self._memory_repo = memory_repo
        self._evolution_repo = evolution_repo

    async def consolidate_window(
        self, *, user_id: UUID, window_start: datetime, window_end: datetime
    ) -> ConsolidationResult:
        memories = await self._memory_repo.list_memories(user_id, limit=200)
        in_window = [
            m
            for m in memories
            if m.created_at is None or (window_start <= m.created_at <= window_end)
        ]
        fingerprint_src = "|".join(
            sorted(f"{m.memory_id}:{m.status.value}:{m.content}" for m in in_window)
        )
        input_hash = hashlib.sha256(fingerprint_src.encode("utf-8")).hexdigest()

        if await self._evolution_repo.has_consolidation_run(
            user_id, window_start, window_end, input_hash
        ):
            return ConsolidationResult(
                skipped=True,
                input_hash=input_hash,
                memories_scanned=len(in_window),
                summary={"note": "already consolidated (idempotent skip)"},
            )

        by_type: dict[str, int] = {}
        pending_count = 0
        for m in in_window:
            by_type[m.memory_type.value] = by_type.get(m.memory_type.value, 0) + 1
            if m.status.value == "pending_confirmation":
                pending_count += 1

        summary = {
            "total_memories": len(in_window),
            "by_type": by_type,
            "pending_confirmation": pending_count,
        }
        await self._evolution_repo.record_consolidation_run(
            user_id, window_start, window_end, input_hash, summary
        )
        return ConsolidationResult(
            skipped=False,
            input_hash=input_hash,
            memories_scanned=len(in_window),
            summary=summary,
        )
