"""OpenAI 兼容向量模型适配器（支持 DashScope text-embedding-v3 / OpenAI / Ollama）。"""
import httpx

from infrastructure.config.models_config import EmbeddingEndpointConfig


class EmbeddingProviderError(RuntimeError):
    pass


class OpenAICompatibleEmbeddingProvider:
    def __init__(
        self,
        config: EmbeddingEndpointConfig,
        *,
        api_key: str = "",
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._api_key = api_key
        self._timeout = timeout
        self._external_client = client

    @property
    def model_name(self) -> str:
        return self._config.model

    @property
    def dimensions(self) -> int:
        return self._config.dimensions

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        url = f"{self._config.base_url.rstrip('/')}/embeddings"
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": self._config.model,
            "input": texts,
            "dimensions": self._config.dimensions,
        }
        try:
            if self._external_client is not None:
                resp = await self._external_client.post(
                    url, json=payload, headers=headers, timeout=self._timeout
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.post(url, json=payload, headers=headers)
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
            raise EmbeddingProviderError(
                f"Embedding network error: {type(exc).__name__}"
            ) from exc

        if resp.status_code >= 400:
            raise EmbeddingProviderError(f"Embedding HTTP {resp.status_code}")

        data = resp.json().get("data") or []
        data.sort(key=lambda item: item.get("index", 0))
        return [item["embedding"] for item in data]
