"""固定历史对话回归测试集 v1（Phase 3）：验证事实/推测分离与重复记忆去重。"""
import json
from uuid import uuid4

import pytest

from core.domain.memory import MemoryStatus, MemoryType, SourceType
from core.memory.extractor import MemoryExtractor
from core.ports.llm import ChatResponse


class InMemoryMemoryRepo:
    def __init__(self) -> None:
        self.memories = []
        self.episodes = []
        self.profiles = []
        self.embeddings = {}

    async def create_memory(self, item, *, actor="", reason=""):
        self.memories.append(item)
        return item

    async def list_memories(self, user_id, **kwargs):
        return [m for m in self.memories if m.user_id == user_id]

    async def save_embedding(self, memory_id, user_id, embedding_model, vector):
        self.embeddings[(memory_id, embedding_model)] = vector

    async def create_episode(self, item):
        self.episodes.append(item)
        return item

    async def upsert_profile_item(self, item):
        self.profiles.append(item)
        return item


class StubExtractorLLM:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    async def chat(self, messages, **kwargs):
        return ChatResponse(content=json.dumps(self._payload, ensure_ascii=False))


@pytest.mark.asyncio
async def test_regression_fact_vs_inference_and_deduplication():
    payload = {
        "memories": [
            {
                "memory_type": "episodic",
                "topic": "旅行",
                "content": "去年夏天独自去了京都旅行",
                "source_type": "user_fact",
                "confidence": 0.95,
                "importance": 0.8,
            },
            {
                "memory_type": "inference",
                "topic": "性格",
                "content": "可能更享受独处和慢节奏生活",
                "source_type": "user_fact",  # 故意构造错误标注，验证提取器会强制纠偏
                "confidence": 0.85,
                "importance": 0.5,
            },
        ],
        "episodes": [
            {
                "title": "京都独自旅行",
                "description": "去年夏天独自在京都旅行，喜欢清晨在鸭川散步",
                "topic": "旅行",
                "event_time_text": "去年夏天",
                "participants": ["用户"],
            }
        ],
        "profile_updates": [],
    }
    repo = InMemoryMemoryRepo()
    extractor = MemoryExtractor(llm=StubExtractorLLM(payload), repo=repo)
    uid = uuid4()

    res1 = await extractor.extract_from_turn(
        user_id=uid,
        conversation_id=uuid4(),
        user_message_id=uuid4(),
        user_content="去年夏天我独自去了京都旅行",
    )
    assert len(res1.created_memories) == 2
    fact_mem = res1.created_memories[0]
    inf_mem = res1.created_memories[1]
    assert fact_mem.source_type == SourceType.USER_FACT
    assert fact_mem.status == MemoryStatus.ACTIVE
    assert inf_mem.memory_type == MemoryType.INFERENCE
    assert inf_mem.source_type == SourceType.AI_INFERENCE
    assert inf_mem.status == MemoryStatus.PENDING_CONFIRMATION

    # 重复执行同样内容，应被去重跳过
    res2 = await extractor.extract_from_turn(
        user_id=uid,
        conversation_id=uuid4(),
        user_message_id=uuid4(),
        user_content="去年夏天我独自去了京都旅行",
    )
    assert len(res2.created_memories) == 0
    assert res2.skipped_duplicates == 2
