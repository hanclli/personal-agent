"""OpenAI 兼容聊天模型适配器（含重试与主备降级）。

直接基于 httpx.AsyncClient 调用标准 /chat/completions 接口，
无需绑定特定厂商 SDK，同时兼容 OpenAI、Ollama(/v1)、vLLM(/v1) 等服务。
"""
import asyncio
import logging

import httpx

from core.ports.llm import ChatMessage, ChatModelProvider, ChatResponse
from infrastructure.config.models_config import ChatEndpointConfig

logger = logging.getLogger(__name__)


def _error_detail(resp) -> str:
    try:
        err = (resp.json() or {}).get("error") or {}
        return "code=%s message=%s" % (err.get("code"), str(err.get("message") or "")[:200])
    except Exception:
        return "body=" + resp.text[:200]


class LLMProviderError(RuntimeError):
    """模型调用失败异常（包含可重试标记，供降级层决策）。"""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class OpenAICompatibleChatProvider:
    """单端点 OpenAI 兼容聊天模型适配器。"""

    def __init__(
        self,
        config: ChatEndpointConfig,
        *,
        api_key: str = "",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._api_key = api_key
        self._external_client = client

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> ChatResponse:
        target_model = model or self._config.model
        target_temp = (
            self._config.temperature if temperature is None else temperature
        )
        req_timeout = timeout or self._config.timeout
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"

        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        payload = {
            "model": target_model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": target_temp,
        }

        try:
            if self._external_client is not None:
                resp = await self._external_client.post(
                    url, json=payload, headers=headers, timeout=req_timeout
                )
            else:
                async with httpx.AsyncClient(timeout=req_timeout) as client:
                    resp = await client.post(url, json=payload, headers=headers)
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
            raise LLMProviderError(
                f"LLM network/timeout error: {type(exc).__name__}", retryable=True
            ) from exc

        if resp.status_code == 429 or resp.status_code >= 500:
            raise LLMProviderError(
                "LLM transient HTTP %s: " % resp.status_code + _error_detail(resp), retryable=True
            )
        if resp.status_code >= 400:
            raise LLMProviderError(
                "LLM client HTTP %s: " % resp.status_code + _error_detail(resp), retryable=False
            )

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise LLMProviderError("LLM returned empty choices", retryable=False)

        content = (choices[0].get("message") or {}).get("content") or ""
        return ChatResponse(
            content=content,
            model=data.get("model") or target_model,
            usage=data.get("usage") or {},
        )


class ResilientChatProvider:
    """带指数退避重试与主备降级的模型包装器。

    - 仅对 retryable=True 的瞬时错误（超时、断连、429、5xx）重试。
    - 主模型耗尽重试或发生不可重试错误且配置了 fallback 时，自动降级到备用模型。
    """

    def __init__(
        self,
        primary: ChatModelProvider,
        *,
        fallback: ChatModelProvider | None = None,
        max_retries: int = 2,
        backoff_base: float = 0.5,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._max_retries = max_retries
        self._backoff_base = backoff_base

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> ChatResponse:
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return await self._primary.chat(
                    messages,
                    model=model,
                    temperature=temperature,
                    timeout=timeout,
                )
            except LLMProviderError as exc:
                last_exc = exc
                if not exc.retryable or attempt >= self._max_retries:
                    break
                delay = self._backoff_base * (2**attempt)
                logger.warning(
                    "primary LLM retry attempt=%s delay=%.2fs reason=%s",
                    attempt + 1,
                    delay,
                    exc,
                )
                await asyncio.sleep(delay)

        if self._fallback is not None:
            logger.warning("primary LLM failed, falling back to secondary provider")
            # 降级时不透传主模型的 model 名称，使用备用端点自身配置的默认模型
            try:
                return await self._fallback.chat(
                    messages,
                    model=None,
                    temperature=temperature,
                    timeout=timeout,
                )
            except LLMProviderError as fb_exc:
                raise LLMProviderError(
                    "primary failed: %s; fallback failed: %s" % (last_exc, fb_exc),
                    retryable=fb_exc.retryable,
                ) from fb_exc

        assert last_exc is not None
        raise last_exc
