"""OpenAI 兼容聊天模型适配器（含重试与主备降级）。

直接基于 httpx.AsyncClient 调用标准 /chat/completions 接口，
无需绑定特定厂商 SDK，同时兼容 OpenAI、Ollama(/v1)、vLLM(/v1) 等服务。
"""
import asyncio
import json
import logging

import httpx

from core.ports.llm import ChatMessage, ChatModelProvider, ChatResponse, StreamChunk
from infrastructure.config.models_config import ChatEndpointConfig

logger = logging.getLogger(__name__)


def _format_openai_message(m: ChatMessage) -> dict:
    if not m.images:
        return {"role": m.role, "content": m.content}
    parts: list[dict] = [{"type": "text", "text": m.content or "请描述并分析这张图片。"}]
    for img in m.images:
        parts.append({"type": "image_url", "image_url": {"url": img}})
    return {"role": m.role, "content": parts}


def _error_detail(resp) -> str:
    try:
        err = (resp.json() or {}).get("error") or {}
        return "code=%s message=%s" % (err.get("code"), str(err.get("message") or "")[:200])
    except Exception:
        return "body=" + resp.text[:200]



_LLM_RUNTIME_STATUS: dict = {
    "primary_ok": True,
    "using_fallback": False,
    "arrearage": False,
    "active_model": "",
    # verified=False 表示当前进程还没实际检测过模型可用性，页面不能冒充已连接
    "verified": False,
    "last_error": "",
}


def get_llm_runtime_status() -> dict:
    return dict(_LLM_RUNTIME_STATUS)


def set_llm_runtime_status(**kwargs) -> dict:
    _LLM_RUNTIME_STATUS.update(kwargs)
    return dict(_LLM_RUNTIME_STATUS)


def _is_arrearage_error(exc: Exception | None) -> bool:
    if exc is None:
        return False
    msg = str(exc).lower()
    return "arrearage" in msg or "overdue" in msg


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
            "messages": [_format_openai_message(m) for m in messages],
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


    async def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ):
        # 流式接口与一次性接口共用同一端点，仅请求体增加 stream=true，逐块产出增量内容
        target_model = model or self._config.model
        target_temp = self._config.temperature if temperature is None else temperature
        req_timeout = timeout or self._config.timeout
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": target_model,
            "messages": [_format_openai_message(m) for m in messages],
            "temperature": target_temp,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        try:
            if self._external_client is not None:
                async with self._external_client.stream(
                    "POST", url, json=payload, headers=headers, timeout=req_timeout
                ) as resp:
                    async for chunk in self._iter_sse(resp, target_model):
                        yield chunk
            else:
                async with httpx.AsyncClient(timeout=req_timeout) as client:
                    async with client.stream(
                        "POST", url, json=payload, headers=headers
                    ) as resp:
                        async for chunk in self._iter_sse(resp, target_model):
                            yield chunk
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
            raise LLMProviderError(
                f"LLM network/timeout error: {type(exc).__name__}", retryable=True
            ) from exc

    @staticmethod
    async def _iter_sse(resp, target_model: str):
        if resp.status_code >= 400:
            # 先把错误响应体读完再取详情，否则流式响应还没下载就读不到错误信息
            await resp.aread()
        if resp.status_code == 429 or resp.status_code >= 500:
            raise LLMProviderError(
                "LLM transient HTTP %s: " % resp.status_code + _error_detail(resp), retryable=True
            )
        if resp.status_code >= 400:
            raise LLMProviderError(
                "LLM client HTTP %s: " % resp.status_code + _error_detail(resp), retryable=False
            )
        usage: dict = {}
        last_model = target_model
        async for line in resp.aiter_lines():
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            if obj.get("usage"):
                usage = obj["usage"]
            if obj.get("model"):
                last_model = obj["model"]
            choices = obj.get("choices") or []
            delta = ""
            if choices:
                first = choices[0]
                delta = (
                    (first.get("delta") or {}).get("content")
                    or (first.get("message") or {}).get("content")
                    or ""
                )
            if delta:
                yield StreamChunk(content_delta=delta, model=last_model)
        yield StreamChunk(content_delta="", model=last_model, usage=usage, done=True)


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
                resp = await self._primary.chat(
                    messages,
                    model=model,
                    temperature=temperature,
                    timeout=timeout,
                )
                _LLM_RUNTIME_STATUS.update(
                    primary_ok=True,
                    using_fallback=False,
                    arrearage=False,
                    active_model=resp.model,
                    verified=True,
                    last_error="",
                )
                return resp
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
            _LLM_RUNTIME_STATUS.update(
                primary_ok=False,
                arrearage=_is_arrearage_error(last_exc),
                last_error=str(last_exc)[:300] if last_exc else "",
            )
            try:
                resp = await self._fallback.chat(
                    messages,
                    model=None,
                    temperature=temperature,
                    timeout=timeout,
                )
                _LLM_RUNTIME_STATUS.update(
                    using_fallback=True,
                    active_model=resp.model,
                    verified=True,
                )
                return resp
            except LLMProviderError as fb_exc:
                raise LLMProviderError(
                    "primary failed: %s; fallback failed: %s" % (last_exc, fb_exc),
                    retryable=fb_exc.retryable,
                ) from fb_exc

        assert last_exc is not None
        raise last_exc
    async def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ):
        # 已经向客户端吐过字后主模型再出错不能无痕切备用（会拼出两段重复回复），直接报错；
        # 只有第一个字节吐出之前失败时，才允许透明降级到本地模型
        emitted = False
        last_model = ""
        if getattr(self._primary, "chat_stream", None) is None:
            resp = await self._primary.chat(
                messages, model=model, temperature=temperature, timeout=timeout
            )
            yield StreamChunk(content_delta=resp.content, model=resp.model, usage=resp.usage, done=True)
            return
        last_exc: Exception | None = None
        try:
            async for chunk in self._primary.chat_stream(
                messages, model=model, temperature=temperature, timeout=timeout
            ):
                emitted = True
                if chunk.model:
                    last_model = chunk.model
                yield chunk
            _LLM_RUNTIME_STATUS.update(
                primary_ok=True,
                using_fallback=False,
                arrearage=False,
                active_model=last_model,
                verified=True,
                last_error="",
            )
            return
        except LLMProviderError as exc:
            if emitted:
                raise
            last_exc = exc
        if self._fallback is not None:
            logger.warning("primary LLM stream failed before first token, falling back to secondary provider")
            _LLM_RUNTIME_STATUS.update(
                primary_ok=False,
                arrearage=_is_arrearage_error(last_exc),
                last_error=str(last_exc)[:300] if last_exc else "",
            )
            if getattr(self._fallback, "chat_stream", None) is None:
                resp = await self._fallback.chat(
                    messages, model=None, temperature=temperature, timeout=timeout
                )
                _LLM_RUNTIME_STATUS.update(using_fallback=True, active_model=resp.model)
                yield StreamChunk(content_delta=resp.content, model=resp.model, usage=resp.usage, done=True)
                return
            fb_model = last_model
            async for chunk in self._fallback.chat_stream(
                messages, model=None, temperature=temperature, timeout=timeout
            ):
                if chunk.model:
                    fb_model = chunk.model
                yield chunk
            _LLM_RUNTIME_STATUS.update(using_fallback=True, active_model=fb_model, verified=True)
            return
        assert last_exc is not None
        raise last_exc

