"""ChatService 多轮对话编排单元测试（使用内存 Mock Repo 与 Mock LLM）。"""
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest

from core.agent.chat_service import ChatAttachment, ChatService, ConversationNotFoundError
from core.ports.llm import ChatMessage, ChatResponse, StreamChunk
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

    async def delete_conversation(self, conversation_id):
        if conversation_id not in self.conversations:
            return False
        del self.conversations[conversation_id]
        self.messages.pop(conversation_id, None)
        return True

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

    async def chat_stream(self, messages, *, model=None, temperature=None, timeout=None):
        self.received_history.append(list(messages))
        text = messages[-1].content
        for part in (text[:2], text[2:]):
            if part:
                yield StreamChunk(content_delta=part, model=model or "mock-gpt")
        yield StreamChunk(model=model or "mock-gpt", usage={"total_tokens": 10}, done=True)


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


@pytest.mark.asyncio
async def test_send_message_with_text_attachment_includes_content_and_metadata():
    repo = InMemoryConversationRepo()
    llm = EchoLLM()
    service = ChatService(repo=repo, llm=llm)

    result = await service.send_message(
        "总结附件",
        attachments=[ChatAttachment(name="notes.txt", text="文件正文XYZ")],
    )

    saved = await repo.list_messages(result.conversation_id)
    # 附件全文拼进用户消息存入历史，后续轮次还能看到
    assert "文件正文XYZ" in saved[0].content
    assert saved[0].metadata["attachments"][0]["name"] == "notes.txt"
    # 本轮发给 LLM 的最后一条用户消息也包含附件全文
    assert "文件正文XYZ" in llm.received_history[0][-1].content


@pytest.mark.asyncio
async def test_send_message_attachment_only_uses_filename_as_title():
    repo = InMemoryConversationRepo()
    llm = EchoLLM()
    service = ChatService(repo=repo, llm=llm)

    result = await service.send_message(
        "", attachments=[ChatAttachment(name="only.txt", text="abc")]
    )

    conv = repo.conversations[result.conversation_id]
    assert conv.title == "only.txt"
    assert "abc" in repo.messages[result.conversation_id][0].content


@pytest.mark.asyncio
async def test_delete_conversation_removes_messages():
    repo = InMemoryConversationRepo()
    llm = EchoLLM()
    service = ChatService(repo=repo, llm=llm)
    turn = await service.send_message("hi")

    assert await repo.delete_conversation(turn.conversation_id) is True
    assert await repo.get_conversation(turn.conversation_id) is None
    # 重复删除返回 False，路由层据此返回 404
    assert await repo.delete_conversation(turn.conversation_id) is False


@pytest.mark.asyncio
async def test_send_message_stream_yields_meta_delta_done_and_persists():
    repo = InMemoryConversationRepo()
    llm = EchoLLM()
    service = ChatService(repo=repo, llm=llm)

    events = [ev async for ev in service.send_message_stream("hello")]

    assert events[0]["type"] == "meta"
    assert events[-1]["type"] == "done"
    assert events[-1]["reply"] == "hello"
    assert "".join(ev["content"] for ev in events if ev["type"] == "delta") == "hello"
    saved = await repo.list_messages(UUID(events[-1]["conversation_id"]))
    assert saved[-1].role == "assistant"
    assert saved[-1].content == "hello"
    # 系统提示词必须如实说明代码审查机制与对话能力边界，防止模型编造「我没有后台」
    system_content = llm.received_history[0][0].content
    assert "代码自审" in system_content
    assert "工作区" in system_content
