"""认知演进与幂等记忆整理回归测试集 v2（Phase 4）。"""
from datetime import datetime, timezone
import json
from uuid import uuid4

import pytest

from core.domain.evolution import BeliefItem, CognitiveEvolutionItem
from core.domain.memory import MemoryItem, MemoryType, SourceType
from core.evolution.tracker import EvolutionTracker
from core.memory.consolidator import MemoryConsolidator
from core.ports.llm import ChatResponse


class InMemoryEvolutionRepo:
    def __init__(self) -> None:
        self.beliefs: list[BeliefItem] = []
        self.evolutions: list[CognitiveEvolutionItem] = []
        self.runs: set[tuple] = set()

    async def create_belief(self, item: BeliefItem) -> BeliefItem:
        self.beliefs.append(item)
        return item

    async def list_beliefs(self, user_id, *, topic=None, include_superseded=True, limit=50):
        out = [b for b in self.beliefs if b.user_id == user_id]
        if topic:
            out = [b for b in out if b.topic == topic]
        if not include_superseded:
            out = [b for b in out if b.status == "active"]
        return list(reversed(out))[:limit]

    async def supersede_belief(
        self, old_belief_id, new_belief, *, change_reason, source_memory_ids=None, confidence=0.8
    ):
        old = next(b for b in self.beliefs if b.belief_id == old_belief_id)
        old.status = "superseded"
        old.valid_until = datetime.now(timezone.utc)
        self.beliefs.append(new_belief)
        evo = CognitiveEvolutionItem(
            user_id=new_belief.user_id,
            topic=new_belief.topic,
            previous_belief_id=old_belief_id,
            current_belief_id=new_belief.belief_id,
            change_reason=change_reason,
            previous_statement=old.statement,
            current_statement=new_belief.statement,
        )
        self.evolutions.append(evo)
        return new_belief, evo

    async def has_consolidation_run(self, user_id, ws, we, ih):
        return (user_id, ws, we, ih) in self.runs

    async def record_consolidation_run(self, user_id, ws, we, ih, summary):
        self.runs.add((user_id, ws, we, ih))
        return uuid4()


class StubEvolveLLM:
    async def chat(self, messages, **kwargs):
        return ChatResponse(
            content=json.dumps(
                {
                    "relation": "evolved",
                    "new_statement": "现在意识到冲突中也有自身沟通需求未被表达的因素",
                    "change_reason": "经过复盘，从单方面归因转向双向反思",
                    "confidence": 0.9,
                },
                ensure_ascii=False,
            )
        )


@pytest.mark.asyncio
async def test_belief_evolution_preserves_old_history():
    repo = InMemoryEvolutionRepo()
    tracker = EvolutionTracker(llm=StubEvolveLLM(), repo=repo)
    uid = uuid4()

    r1 = await tracker.record_or_evolve(
        user_id=uid, topic="亲密关系", statement="过去认为冲突主要是对方不够体贴"
    )
    assert r1.action == "created"

    r2 = await tracker.record_or_evolve(
        user_id=uid,
        topic="亲密关系",
        statement="后来开始意识到其中也存在自身需求和认知模式的影响",
    )
    assert r2.action == "evolved"
    assert r2.evolution is not None
    assert r2.evolution.status == "pending_confirmation"

    all_beliefs = await repo.list_beliefs(uid, topic="亲密关系", include_superseded=True)
    assert len(all_beliefs) == 2
    statuses = {b.status for b in all_beliefs}
    assert statuses == {"active", "superseded"}
    old_b = next(b for b in all_beliefs if b.status == "superseded")
    assert old_b.valid_until is not None


@pytest.mark.asyncio
async def test_consolidation_is_idempotent():
    uid = uuid4()
    mem = MemoryItem(
        user_id=uid,
        memory_type=MemoryType.SEMANTIC,
        content="喜欢结构化思考",
        source_type=SourceType.USER_SUBJECTIVE,
    )

    class StubMemRepo:
        async def list_memories(self, user_id, limit=200):
            return [mem]

    evo_repo = InMemoryEvolutionRepo()
    consolidator = MemoryConsolidator(memory_repo=StubMemRepo(), evolution_repo=evo_repo)
    ws = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
    we = datetime(2026, 12, 24, 0, 0, tzinfo=timezone.utc)

    first = await consolidator.consolidate_window(user_id=uid, window_start=ws, window_end=we)
    assert first.skipped is False
    assert first.memories_scanned == 1

    second = await consolidator.consolidate_window(user_id=uid, window_start=ws, window_end=we)
    assert second.skipped is True
