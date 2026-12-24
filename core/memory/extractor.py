"""异步记忆提取器（Phase 3）。

从单轮对话中提取值得长期保留的 Memory / Episode / ProfileItem：
1. 严格区分事实（user_fact）、主观判断（user_subjective）与 AI 推测（ai_inference）。
2. 禁止将单次临时情绪写入长期画像。
3. 写入前检查重复记忆，避免冗余。
"""
from dataclasses import dataclass, field
import json
import logging
import re
from uuid import UUID

from core.domain.memory import (
    EpisodeItem,
    MemoryItem,
    MemoryStatus,
    MemoryType,
    ProfileItem,
    SourceType,
)
from core.ports.llm import ChatMessage, ChatModelProvider, EmbeddingProvider
from core.ports.memory import MemoryRepo

logger = logging.getLogger(__name__)

EXTRACTION_SYSTEM_PROMPT = """你是个人 AI Agent 的记忆提取器。请从用户的最新发言中提取值得长期记住的信息，输出严格 JSON，不要输出任何额外解释。

规则：
1. 严禁把 AI 推测写成用户事实：
   - 用户明确陈述的客观经历/信息 -> source_type="user_fact"
   - 用户对自己的主观评价/偏好/观点 -> source_type="user_subjective"
   - 你根据上下文推导的假设 -> memory_type="inference", source_type="ai_inference"
2. 寒暄、无信息量的客套、临时一次性的情绪发泄不要提取，返回空数组即可。
3. 输出 JSON 格式：
{
  "memories": [
    {
      "memory_type": "episodic|semantic|preference|intent|observation|inference|procedural",
      "topic": "简短主题",
      "content": "自包含的一句话记忆",
      "source_type": "user_fact|user_subjective|ai_inference",
      "confidence": 0.85,
      "importance": 0.7
    }
  ],
  "episodes": [
    {
      "title": "事件标题",
      "description": "事件经过",
      "topic": "主题",
      "event_time_text": "如 2024年夏天，无则空字符串",
      "participants": ["人物1"]
    }
  ],
  "profile_updates": [
    {
      "category": "basic_info|preference|learning_style|thinking_habit|long_term_goal|current_focus",
      "item_key": "英文下划线键名",
      "item_value": "值",
      "source_type": "user_fact|user_subjective|ai_inference"
    }
  ]
}
"""


@dataclass
class ExtractionResult:
    created_memories: list[MemoryItem] = field(default_factory=list)
    created_episodes: list[EpisodeItem] = field(default_factory=list)
    updated_profiles: list[ProfileItem] = field(default_factory=list)
    skipped_duplicates: int = 0


def _parse_json_payload(raw: str) -> dict:
    cleaned = raw.strip()
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if match:
        cleaned = match.group(1)
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        logger.warning("memory extractor received non-JSON output")
        return {}


class MemoryExtractor:
    def __init__(
        self,
        llm: ChatModelProvider,
        repo: MemoryRepo,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._llm = llm
        self._repo = repo
        self._embedding = embedding_provider

    async def extract_from_turn(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        user_message_id: UUID,
        user_content: str,
        assistant_content: str = "",
    ) -> ExtractionResult:
        prompt_user = f"用户消息：{user_content}"
        if assistant_content:
            prompt_user += f"\n助手回复（仅作上下文参考，不可把助手的话当成用户事实）：{assistant_content}"

        resp = await self._llm.chat(
            [
                ChatMessage(role="system", content=EXTRACTION_SYSTEM_PROMPT),
                ChatMessage(role="user", content=prompt_user),
            ],
            temperature=0.1,
        )
        data = _parse_json_payload(resp.content)
        result = ExtractionResult()

        source_ref = {
            "conversation_id": str(conversation_id),
            "message_ids": [str(user_message_id)],
        }

        existing_memories = await self._repo.list_memories(user_id, limit=100)
        existing_contents = {m.content.strip().lower() for m in existing_memories}

        created_memory_ids: list[str] = []
        for raw_mem in data.get("memories") or []:
            content = str(raw_mem.get("content") or "").strip()
            if not content:
                continue
            if content.lower() in existing_contents:
                result.skipped_duplicates += 1
                continue

            try:
                mtype = MemoryType(raw_mem.get("memory_type", "semantic"))
            except ValueError:
                mtype = MemoryType.SEMANTIC
            try:
                stype = SourceType(raw_mem.get("source_type", "user_subjective"))
            except ValueError:
                stype = SourceType.USER_SUBJECTIVE

            # 强制纠偏：inference 必须是 ai_inference，且默认待用户确认
            if mtype == MemoryType.INFERENCE:
                stype = SourceType.AI_INFERENCE
            confidence = max(0.0, min(1.0, float(raw_mem.get("confidence", 0.8))))
            importance = max(0.0, min(1.0, float(raw_mem.get("importance", 0.5))))
            status = (
                MemoryStatus.PENDING_CONFIRMATION
                if stype == SourceType.AI_INFERENCE or confidence < 0.75
                else MemoryStatus.ACTIVE
            )

            mem = MemoryItem(
                user_id=user_id,
                memory_type=mtype,
                topic=str(raw_mem.get("topic") or "")[:128],
                content=content,
                source_type=stype,
                source_reference=source_ref,
                confidence=confidence,
                importance=importance,
                status=status,
            )
            saved = await self._repo.create_memory(
                mem, actor="worker_extractor", reason="async extraction from conversation"
            )
            existing_contents.add(content.lower())
            result.created_memories.append(saved)
            created_memory_ids.append(str(saved.memory_id))

            if self._embedding is not None:
                try:
                    vecs = await self._embedding.embed([saved.content])
                    if vecs:
                        await self._repo.save_embedding(
                            saved.memory_id,
                            user_id,
                            self._embedding.model_name,
                            vecs[0],
                        )
                except Exception as exc:
                    logger.warning("embedding generation failed type=%s", type(exc).__name__)

        for raw_ep in data.get("episodes") or []:
            title = str(raw_ep.get("title") or "").strip()
            desc = str(raw_ep.get("description") or "").strip()
            if not title or not desc:
                continue
            ep = EpisodeItem(
                user_id=user_id,
                title=title,
                description=desc,
                topic=str(raw_ep.get("topic") or ""),
                event_time_text=str(raw_ep.get("event_time_text") or ""),
                participants=[str(p) for p in (raw_ep.get("participants") or [])],
                source_message_ids=[str(user_message_id)],
            )
            result.created_episodes.append(await self._repo.create_episode(ep))

        for raw_prof in data.get("profile_updates") or []:
            key = str(raw_prof.get("item_key") or "").strip()
            val = raw_prof.get("item_value")
            if not key or val is None or val == "":
                continue
            try:
                stype = SourceType(raw_prof.get("source_type", "user_subjective"))
            except ValueError:
                stype = SourceType.USER_SUBJECTIVE
            prof = ProfileItem(
                user_id=user_id,
                category=str(raw_prof.get("category") or "preference"),
                item_key=key,
                item_value=val,
                source_type=stype,
                source_memory_ids=created_memory_ids,
                status="pending_confirmation" if stype == SourceType.AI_INFERENCE else "active",
            )
            result.updated_profiles.append(await self._repo.upsert_profile_item(prof))

        return result
