"""个人记忆核心领域模型（Phase 3）。

核心不变量：事实与推测严格分离。
- memory_type == "inference" 时，source_type 必须为 "ai_inference"，且默认进入 pending_confirmation。
- 所有记忆必须携带来源（source_reference）与时间锚点（valid_from）。
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID, uuid4


class MemoryType(StrEnum):
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PREFERENCE = "preference"
    INTENT = "intent"
    OBSERVATION = "observation"
    INFERENCE = "inference"
    PROCEDURAL = "procedural"


class SourceType(StrEnum):
    USER_FACT = "user_fact"
    USER_SUBJECTIVE = "user_subjective"
    AI_INFERENCE = "ai_inference"
    USER_CONFIRMED = "user_confirmed"


class MemoryStatus(StrEnum):
    ACTIVE = "active"
    PENDING_CONFIRMATION = "pending_confirmation"
    SUPERSEDED = "superseded"
    DISPUTED = "disputed"
    DELETED = "deleted"


@dataclass
class MemoryItem:
    user_id: UUID
    memory_type: MemoryType
    content: str
    source_type: SourceType
    topic: str = ""
    source_reference: dict = field(default_factory=dict)
    confidence: float = 0.8
    importance: float = 0.5
    valid_from: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    valid_until: datetime | None = None
    status: MemoryStatus = MemoryStatus.ACTIVE
    memory_id: UUID = field(default_factory=uuid4)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        # 强制执行事实与推测分离不变量：AI 推测不能伪装成用户事实
        if self.memory_type == MemoryType.INFERENCE and self.source_type != SourceType.AI_INFERENCE:
            raise ValueError("memory_type=inference must have source_type=ai_inference")


@dataclass
class EpisodeItem:
    user_id: UUID
    title: str
    description: str
    topic: str = ""
    event_time: datetime | None = None
    event_time_text: str = ""
    participants: list[str] = field(default_factory=list)
    source_message_ids: list[str] = field(default_factory=list)
    confidence: float = 0.8
    status: str = "active"
    episode_id: UUID = field(default_factory=uuid4)
    created_at: datetime | None = None


@dataclass
class ProfileItem:
    user_id: UUID
    category: str
    item_key: str
    item_value: dict | str
    source_type: SourceType
    source_memory_ids: list[str] = field(default_factory=list)
    confidence: float = 0.8
    status: str = "active"
    profile_item_id: UUID = field(default_factory=uuid4)
    updated_at: datetime | None = None


@dataclass
class RetrievedMemory:
    memory: MemoryItem
    score: float
    semantic_score: float = 0.0
    keyword_score: float = 0.0
