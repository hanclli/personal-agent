"""模型适配层抽象接口（Ports）。

业务层只依赖这里的 Protocol，不直接依赖任何厂商 SDK。
Phase 2 将实现 OpenAI 兼容适配器（adapters/llm/），Phase 3 实现 Embedding。
拆分 Chat 与 Embedding 两个接口，避免单一 Provider 职责混杂。
换模型只需更换 adapters 实现与外置配置，记忆数据不受影响。
"""
from dataclasses import dataclass, field
from typing import AsyncIterator, Protocol


@dataclass
class ChatMessage:
    role: str  # system / user / assistant / tool
    content: str
    images: list[str] = field(default_factory=list)


@dataclass
class ChatResponse:
    content: str
    model: str = ""
    usage: dict = field(default_factory=dict)


@dataclass
class StreamChunk:
    """流式输出的一个增量片段；done=True 的最后一块可携带 usage 统计。"""

    content_delta: str = ""
    model: str = ""
    usage: dict = field(default_factory=dict)
    done: bool = False


class ChatModelProvider(Protocol):
    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> ChatResponse: ...

    async def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> AsyncIterator[StreamChunk]: ...


class EmbeddingProvider(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    async def embed(self, texts: list[str]) -> list[list[float]]: ...
