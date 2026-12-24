"""从外置配置构建 ChatModelProvider 与 EmbeddingProvider 的工厂函数。"""
from adapters.embedding.openai_compatible import OpenAICompatibleEmbeddingProvider
from adapters.llm.openai_compatible import (
    OpenAICompatibleChatProvider,
    ResilientChatProvider,
)
from core.ports.llm import ChatModelProvider, EmbeddingProvider
from infrastructure.config.models_config import ModelsConfig


def build_chat_provider(
    models_config: ModelsConfig, *, api_key: str = ""
) -> ChatModelProvider:
    primary = OpenAICompatibleChatProvider(
        models_config.chat.primary, api_key=api_key
    )
    fallback = None
    if models_config.chat.fallback is not None and models_config.chat.fallback.enabled:
        fallback = OpenAICompatibleChatProvider(
            models_config.chat.fallback, api_key=api_key
        )
    return ResilientChatProvider(
        primary,
        fallback=fallback,
        max_retries=models_config.chat.primary.max_retries,
    )


def build_embedding_provider(
    models_config: ModelsConfig, *, api_key: str = ""
) -> EmbeddingProvider | None:
    if models_config.embedding is None:
        return None
    return OpenAICompatibleEmbeddingProvider(
        models_config.embedding.active, api_key=api_key
    )
