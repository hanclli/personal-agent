"""记忆存储、检索与异步任务队列抽象接口（Ports）。"""
from typing import Protocol
from uuid import UUID

from core.domain.memory import EpisodeItem, MemoryItem, ProfileItem, RetrievedMemory


class MemoryRepo(Protocol):
    async def create_memory(
        self, item: MemoryItem, *, actor: str = "worker_extractor", reason: str = ""
    ) -> MemoryItem: ...

    async def get_memory(self, memory_id: UUID) -> MemoryItem | None: ...

    async def list_memories(
        self,
        user_id: UUID,
        *,
        memory_type: str | None = None,
        status: str | None = None,
        source_type: str | None = None,
        limit: int = 50,
    ) -> list[MemoryItem]: ...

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
    ) -> MemoryItem | None: ...

    async def delete_memory(
        self, memory_id: UUID, *, actor: str = "user", reason: str = ""
    ) -> bool: ...

    async def save_embedding(
        self,
        memory_id: UUID,
        user_id: UUID,
        embedding_model: str,
        vector: list[float],
    ) -> None: ...

    async def hybrid_search(
        self,
        user_id: UUID,
        query_text: str,
        query_vector: list[float] | None,
        *,
        embedding_model: str = "",
        limit: int = 8,
        include_pending: bool = True,
    ) -> list[RetrievedMemory]: ...

    async def create_episode(self, item: EpisodeItem) -> EpisodeItem: ...

    async def list_episodes(self, user_id: UUID, limit: int = 50) -> list[EpisodeItem]: ...

    async def upsert_profile_item(self, item: ProfileItem) -> ProfileItem: ...

    async def list_profile_items(self, user_id: UUID) -> list[ProfileItem]: ...


class AsyncJobQueue(Protocol):
    async def enqueue(self, job_type: str, payload: dict) -> UUID: ...

    async def claim_next(self) -> dict | None: ...

    async def complete(self, job_id: UUID) -> None: ...

    async def fail(self, job_id: UUID, error: str) -> None: ...
