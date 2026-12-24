"""认知演进核心领域模型（Phase 4）。

关键原则：用户的观点可能随时间变化，严禁直接覆盖旧观点。
新观点产生时，旧 Belief 置为 superseded 并写入 valid_until，
同时生成一条 CognitiveEvolution 记录连接旧观点与新观点。
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import UUID, uuid4


@dataclass
class BeliefItem:
    user_id: UUID
    topic: str
    statement: str
    source_type: str = "user_subjective"
    source_memory_ids: list[str] = field(default_factory=list)
    confidence: float = 0.8
    valid_from: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    valid_until: datetime | None = None
    status: str = "active"
    belief_id: UUID = field(default_factory=uuid4)
    created_at: datetime | None = None


@dataclass
class CognitiveEvolutionItem:
    user_id: UUID
    topic: str
    previous_belief_id: UUID
    current_belief_id: UUID
    change_reason: str
    source_memory_ids: list[str] = field(default_factory=list)
    confidence: float = 0.8
    status: str = "pending_confirmation"
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    evolution_id: UUID = field(default_factory=uuid4)
    previous_statement: str = ""
    current_statement: str = ""


@dataclass
class RelationshipItem:
    user_id: UUID
    subject_type: str
    subject_id: str
    predicate: str
    object_type: str
    object_id: str
    attributes: dict = field(default_factory=dict)
    source_memory_ids: list[str] = field(default_factory=list)
    status: str = "active"
    relationship_id: UUID = field(default_factory=uuid4)
