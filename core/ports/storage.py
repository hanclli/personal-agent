"""存储层抽象接口（Ports）。

core/* 业务编排层只依赖这里的 Protocol 与纯数据对象，
不直接依赖 SQLAlchemy ORM 模型或具体数据库驱动。
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID


@dataclass
class ConversationRecord:
    conversation_id: UUID
    user_id: UUID
    title: str
    metadata: dict = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass
class MessageRecord:
    message_id: UUID
    conversation_id: UUID
    user_id: UUID
    role: str
    content: str
    metadata: dict = field(default_factory=dict)
    created_at: datetime | None = None


class ConversationRepo(Protocol):
    async def ensure_default_user(self) -> UUID: ...

    async def create_conversation(
        self, user_id: UUID, title: str = "", metadata: dict | None = None
    ) -> ConversationRecord: ...

    async def get_conversation(
        self, conversation_id: UUID
    ) -> ConversationRecord | None: ...

    async def list_conversations(
        self, user_id: UUID, limit: int = 20, offset: int = 0
    ) -> list[ConversationRecord]: ...

    async def delete_conversation(
        self, conversation_id: UUID
    ) -> bool: ...

    async def add_message(
        self,
        conversation_id: UUID,
        user_id: UUID,
        role: str,
        content: str,
        metadata: dict | None = None,
    ) -> MessageRecord: ...

    async def list_messages(
        self, conversation_id: UUID, limit: int = 50
    ) -> list[MessageRecord]: ...
