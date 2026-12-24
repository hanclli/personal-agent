"""基于 SQLAlchemy AsyncSession 的对话仓储实现。"""
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from adapters.storage.models import ConversationORM, MessageORM, UserORM
from core.ports.storage import ConversationRecord, MessageRecord


def _to_conv_record(row: ConversationORM) -> ConversationRecord:
    return ConversationRecord(
        conversation_id=row.conversation_id,
        user_id=row.user_id,
        title=row.title,
        metadata=row.meta or {},
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_msg_record(row: MessageORM) -> MessageRecord:
    return MessageRecord(
        message_id=row.message_id,
        conversation_id=row.conversation_id,
        user_id=row.user_id,
        role=row.role,
        content=row.content,
        metadata=row.meta or {},
        created_at=row.created_at,
    )


class SQLAlchemyConversationRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ensure_default_user(self) -> UUID:
        """确保个人单用户默认账号存在，返回其 user_id。"""
        result = await self._session.execute(
            select(UserORM).where(UserORM.username == "default")
        )
        user = result.scalar_one_or_none()
        if user is None:
            user = UserORM(username="default", display_name="Default User")
            self._session.add(user)
            await self._session.commit()
            await self._session.refresh(user)
        return user.user_id

    async def create_conversation(
        self, user_id: UUID, title: str = "", metadata: dict | None = None
    ) -> ConversationRecord:
        conv = ConversationORM(
            user_id=user_id,
            title=title[:256],
            meta=metadata or {},
        )
        self._session.add(conv)
        await self._session.commit()
        await self._session.refresh(conv)
        return _to_conv_record(conv)

    async def get_conversation(
        self, conversation_id: UUID
    ) -> ConversationRecord | None:
        result = await self._session.execute(
            select(ConversationORM).where(
                ConversationORM.conversation_id == conversation_id
            )
        )
        row = result.scalar_one_or_none()
        return _to_conv_record(row) if row else None

    async def list_conversations(
        self, user_id: UUID, limit: int = 20, offset: int = 0
    ) -> list[ConversationRecord]:
        result = await self._session.execute(
            select(ConversationORM)
            .where(ConversationORM.user_id == user_id)
            .order_by(desc(ConversationORM.updated_at))
            .limit(limit)
            .offset(offset)
        )
        return [_to_conv_record(r) for r in result.scalars().all()]

    async def delete_conversation(self, conversation_id: UUID) -> bool:
        """删除会话及其全部消息，返回是否实际删到一行。"""
        # 先删消息再删会话：即使数据库 FK cascade 配置与 ORM 定义不一致也能删干净
        await self._session.execute(
            delete(MessageORM).where(
                MessageORM.conversation_id == conversation_id
            )
        )
        result = await self._session.execute(
            delete(ConversationORM).where(
                ConversationORM.conversation_id == conversation_id
            )
        )
        await self._session.commit()
        return (result.rowcount or 0) > 0

    async def add_message(
        self,
        conversation_id: UUID,
        user_id: UUID,
        role: str,
        content: str,
        metadata: dict | None = None,
    ) -> MessageRecord:
        msg = MessageORM(
            conversation_id=conversation_id,
            user_id=user_id,
            role=role,
            content=content,
            meta=metadata or {},
        )
        self._session.add(msg)
        # 同步刷新会话 updated_at，保证会话列表按最近活跃排序
        conv_res = await self._session.execute(
            select(ConversationORM).where(
                ConversationORM.conversation_id == conversation_id
            )
        )
        conv = conv_res.scalar_one_or_none()
        if conv is not None:
            conv.updated_at = datetime.now(timezone.utc)
        await self._session.commit()
        await self._session.refresh(msg)
        return _to_msg_record(msg)

    async def list_messages(
        self, conversation_id: UUID, limit: int = 50
    ) -> list[MessageRecord]:
        # 取最近 limit 条消息，再按时间正序返回供多轮上下文拼装
        result = await self._session.execute(
            select(MessageORM)
            .where(MessageORM.conversation_id == conversation_id)
            .order_by(desc(MessageORM.created_at))
            .limit(limit)
        )
        rows = list(reversed(result.scalars().all()))
        return [_to_msg_record(r) for r in rows]
