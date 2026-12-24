"""认知演进与幂等整理仓储接口（Ports）。"""
from datetime import datetime
from typing import Protocol
from uuid import UUID

from core.domain.evolution import BeliefItem, CognitiveEvolutionItem


class EvolutionRepo(Protocol):
    async def create_belief(self, item: BeliefItem) -> BeliefItem: ...

    async def list_beliefs(
        self,
        user_id: UUID,
        *,
        topic: str | None = None,
        include_superseded: bool = True,
        limit: int = 50,
    ) -> list[BeliefItem]: ...

    async def supersede_belief(
        self,
        old_belief_id: UUID,
        new_belief: BeliefItem,
        *,
        change_reason: str,
        source_memory_ids: list[str] | None = None,
        confidence: float = 0.8,
    ) -> tuple[BeliefItem, CognitiveEvolutionItem]: ...

    async def list_evolutions(
        self, user_id: UUID, *, topic: str | None = None, limit: int = 50
    ) -> list[CognitiveEvolutionItem]: ...

    async def set_evolution_status(
        self, evolution_id: UUID, status: str
    ) -> CognitiveEvolutionItem | None: ...

    async def has_consolidation_run(
        self, user_id: UUID, window_start: datetime, window_end: datetime, input_hash: str
    ) -> bool: ...

    async def record_consolidation_run(
        self,
        user_id: UUID,
        window_start: datetime,
        window_end: datetime,
        input_hash: str,
        summary: dict,
    ) -> UUID: ...
