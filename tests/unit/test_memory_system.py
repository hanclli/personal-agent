"""Phase 3 记忆领域模型、提取器、上下文组装与 Embedding 适配器单元测试。"""
from datetime import datetime, timezone
import json
from uuid import uuid4

import httpx
import pytest

from adapters.embedding.openai_compatible import OpenAICompatibleEmbeddingProvider
from core.context.builder import ContextBuilder
from core.domain.memory import (
    MemoryItem,
    MemoryStatus,
    MemoryType,
    RetrievedMemory,
    SourceType,
)
from core.memory.extractor import MemoryExtractor
from core.ports.llm import ChatResponse
from infrastructure.config.models_config import EmbeddingEndpointConfig


def test_inference_cannot_masquerade_as_user_fact():
    with pytest.raises(ValueError):
        MemoryItem(
            user_id=uuid4(),
            memory_type=MemoryType.INFERENCE,
            content="用户可能内向",
            source_type=SourceType.USER_FACT,
        )


def test_context_builder_separates_facts_and_inferences():
    uid = uuid4()
    fact = MemoryItem(
        user_id=uid,
        memory_type=MemoryType.EPISODIC,
        content="2024年夏天去了京都",
        source_type=SourceType.USER_FACT,
        valid_from=datetime(2024, 7, 1, tzinfo=timezone.utc),
    )
    inf = MemoryItem(
        user_id=uid,
        memory_type=MemoryType.INFERENCE,
        content="可能偏好安静的旅行方式",
        source_type=SourceType.AI_INFERENCE,
        status=MemoryStatus.PENDING_CONFIRMATION,
        valid_from=datetime(2024, 7, 2, tzinfo=timezone.utc),
    )
    prompt = ContextBuilder().build_system_prompt(
        [RetrievedMemory(memory=fact, score=0.9), RetrievedMemory(memory=inf, score=0.6)]
    )
    assert "【已确认事实与经历】" in prompt
    assert "2024-07-01" in prompt
    assert "【AI 推测（尚未验证）】" in prompt
    assert "可能偏好安静的旅行方式" in prompt


@pytest.mark.asyncio
async def test_embedding_provider_parses_vectors():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/embeddings")
        return httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenAICompatibleEmbeddingProvider(
            EmbeddingEndpointConfig(
                base_url="https://api.example.com/v1",
                model="text-embedding-v3",
                dimensions=3,
            ),
            api_key="sk-test",
            client=client,
        )
        vecs = await provider.embed(["hello"])
    assert vecs == [[0.1, 0.2, 0.3]]
