"""ChatService 多轮对话编排单元测试（使用内存 Mock Repo 与 Mock LLM）。"""
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest

from core.agent.chat_service import ChatService, ConversationNotFoundError
from core.ports.llm import ChatMessage, ChatResponse
from core.ports.storage import ConversationRecord, MessageRecord


class InMemoryConversationRepo:
    def __init__(self) -> None:
        self.default_user_id = uuid4()
        self.conversations: dict[UUID, ConversationRecord] = {}
        self.messages: dict[UUID, list[MessageRecord]] = {}

    async def ensure_default_user(self) -> UUID:
        return self.default_user_id

    async def create_conversation(self, user_id, title="", metadata=None):
        cid = uuid4()
        rec = ConversationRecord(
            conversation_id=cid,
            user_id=user_id,
            title=title,
            metadata=metadata or {},
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        self.conversations[cid] = rec
        self.messages[cid] = []
        return rec

    async def get_conversation(self, conversation_id):
        return self.conversations.get(conversation_id)

    async def list_conversations(self, user_id, limit=20, offset=0):
        return list(self.conversations.values())[offset : offset + limit]

    async def add_message(self, conversation_id, user_id, role, content, metadata=None):
        rec = MessageRecord(
            message_id=uuid4(),
            conversation_id=conversation_id,
            user_id=user_id,
            role=role,
            content=content,
            metadata=metadata or {},
            created_at=datetime.now(timezone.utc),
        )
        self.messages[conversation_id].append(rec)
        return rec

    async def list_messages(self, conversation_id, limit=50):
        return self.messages[conversation_id][-limit:]


class EchoLLM:
    def __init__(self) -> None:
        self.received_history: list[list[ChatMessage]] = []

    async def chat(self, messages, *, model=None, temperature=None, timeout=None):
        self.received_history.append(list(messages))
        return ChatResponse(
            content=f"echo:{messages[-1].content}",
            model=model or "mock-gpt",
            usage={"total_tokens": 10},
        )


@pytest.mark.asyncio
async def test_multi_turn_chat_persists_history_and_passes_context():
    repo = InMemoryConversationRepo()
    llm = EchoLLM()
    service = ChatService(repo=repo, llm=llm)

    turn1 = await service.send_message("我叫小明")
    assert turn1.reply == "echo:我叫小明"
    assert turn1.model == "mock-gpt"

    turn2 = await service.send_message(
        "我刚才说我叫什么？", conversation_id=turn1.conversation_id
    )
    assert turn2.conversation_id == turn1.conversation_id

    # 第二轮发送给 LLM 的消息应包含 system + 第一轮 user/assistant + 第二轮 user（共 4 条）
    second_call = llm.received_history[1]
    assert [m.role for m in second_call] == ["system", "user", "assistant", "user"]
    assert second_call[1].content == "我叫小明"

    saved = await repo.list_messages(turn1.conversation_id)
    assert len(saved) == 4
    assert saved[-1].metadata["model"] == "mock-gpt"


@pytest.mark.asyncio
async def test_send_message_to_unknown_conversation_raises():
    service = ChatService(repo=InMemoryConversationRepo(), llm=EchoLLM())
    with pytest.raises(ConversationNotFoundError):
        await service.send_message("hello", conversation_id=uuid4())
