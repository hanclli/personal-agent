"""OpenAI 兼容 LLM 适配器测试：正常调用、瞬时错误重试、主备降级。"""
import httpx
import pytest

from adapters.llm.openai_compatible import (
    LLMProviderError,
    get_llm_runtime_status,
    OpenAICompatibleChatProvider,
    ResilientChatProvider,
)
from core.ports.llm import ChatMessage, ChatResponse, StreamChunk
from infrastructure.config.models_config import ChatEndpointConfig


@pytest.mark.asyncio
async def test_openai_compatible_chat_success():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["Authorization"] == "Bearer sk-test"
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"role": "assistant", "content": "你好！"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = OpenAICompatibleChatProvider(
            ChatEndpointConfig(base_url="https://api.example.com/v1", model="gpt-4o-mini"),
            api_key="sk-test",
            client=client,
        )
        resp = await provider.chat([ChatMessage(role="user", content="hi")])

    assert resp.content == "你好！"
    assert resp.model == "gpt-4o-mini"
    assert resp.usage["prompt_tokens"] == 5


@pytest.mark.asyncio
async def test_resilient_provider_retries_on_transient_error():
    calls = {"n": 0}

    class FlakyProvider:
        async def chat(self, messages, **kwargs):
            calls["n"] += 1
            if calls["n"] < 2:
                raise LLMProviderError("HTTP 503", retryable=True)
            return ChatResponse(content="recovered", model="primary-model")

    wrapper = ResilientChatProvider(FlakyProvider(), max_retries=2, backoff_base=0.01)
    resp = await wrapper.chat([ChatMessage(role="user", content="ping")])
    assert resp.content == "recovered"
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_resilient_provider_falls_back_when_primary_fails():
    class FailingPrimary:
        async def chat(self, messages, **kwargs):
            raise LLMProviderError("timeout", retryable=True)

    class BackupProvider:
        async def chat(self, messages, **kwargs):
            # 降级时不应强行透传主模型名
            assert kwargs.get("model") is None
            return ChatResponse(content="from fallback", model="ollama-llama3")

    wrapper = ResilientChatProvider(
        FailingPrimary(),
        fallback=BackupProvider(),
        max_retries=1,
        backoff_base=0.01,
    )
    resp = await wrapper.chat(
        [ChatMessage(role="user", content="hello")], model="gpt-4o-mini"
    )
    assert resp.content == "from fallback"
    assert resp.model == "ollama-llama3"


@pytest.mark.asyncio
async def test_provider_error_includes_upstream_code_and_message():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"code": "Arrearage", "message": "Access denied, overdue payment"}},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = OpenAICompatibleChatProvider(
            ChatEndpointConfig(base_url="https://api.example.com/v1", model="qwen-plus"),
            api_key="sk-test",
            client=client,
        )
        with pytest.raises(LLMProviderError) as ei:
            await provider.chat([ChatMessage(role="user", content="hi")])
    assert "Arrearage" in str(ei.value)
    assert "overdue" in str(ei.value)


@pytest.mark.asyncio
async def test_openai_compatible_chat_stream_parses_sse_deltas():
    sse_body = (
        'data: {"model":"qwen-plus","choices":[{"delta":{"content":"你"}}]}\n\n'
        'data: {"model":"qwen-plus","choices":[{"delta":{"content":"好"}}]}\n\n'
        'data: {"model":"qwen-plus","choices":[],"usage":{"total_tokens":7}}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert b'"stream": true' in request.content or b'"stream":true' in request.content
        return httpx.Response(
            200,
            content=sse_body.encode("utf-8"),
            headers={"Content-Type": "text/event-stream"},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = OpenAICompatibleChatProvider(
            ChatEndpointConfig(base_url="https://api.example.com/v1", model="qwen-plus"),
            api_key="sk-test",
            client=client,
        )
        chunks = [c async for c in provider.chat_stream([ChatMessage(role="user", content="hi")])]

    assert "".join(c.content_delta for c in chunks if c.content_delta) == "你好"
    assert chunks[-1].done is True
    assert chunks[-1].usage["total_tokens"] == 7
    assert chunks[-1].model == "qwen-plus"


@pytest.mark.asyncio
async def test_resilient_stream_falls_back_before_first_token():
    class FailingStreamPrimary:
        async def chat_stream(self, messages, **kwargs):
            raise LLMProviderError("HTTP 400 Arrearage", retryable=False)
            yield StreamChunk(content_delta="unreachable")

    class BackupStreamProvider:
        async def chat_stream(self, messages, **kwargs):
            assert kwargs.get("model") is None
            yield StreamChunk(content_delta="本地回复", model="qwen2.5:1.5b")
            yield StreamChunk(model="qwen2.5:1.5b", done=True)

    wrapper = ResilientChatProvider(
        FailingStreamPrimary(), fallback=BackupStreamProvider(), max_retries=0
    )
    chunks = [
        c
        async for c in wrapper.chat_stream(
            [ChatMessage(role="user", content="hi")], model="qwen-plus"
        )
    ]
    assert "".join(c.content_delta for c in chunks) == "本地回复"
    assert get_llm_runtime_status()["verified"] is True
