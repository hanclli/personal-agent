"""认知演进追踪器（Phase 4）。

对比用户在同一主题下的新观点与现有 active Belief：
- 无旧观点 -> 创建新 Belief
- 与旧观点一致 -> 保持不变
- 观点发生变化/深化 -> 将旧 Belief 标记为 superseded（保留 valid_until 历史），
  新建 active Belief 并生成 CognitiveEvolution 记录（默认待用户确认）。
"""
from dataclasses import dataclass
import json
import re
from uuid import UUID

from core.domain.evolution import BeliefItem, CognitiveEvolutionItem
from core.ports.evolution import EvolutionRepo
from core.ports.llm import ChatMessage, ChatModelProvider

EVOLUTION_SYSTEM_PROMPT = """你是个人 AI Agent 的认知演进分析器。
给定用户在某主题下的【旧观点】和【新表达】，判断两者关系并输出严格 JSON（不要输出其他文本）：
{
  "relation": "consistent|evolved|disputed",
  "new_statement": "提炼后的新观点陈述",
  "change_reason": "若 relation 为 evolved/disputed，概括导致认知变化的原因；否则空字符串",
  "confidence": 0.85
}
"""


@dataclass
class BeliefAnalysisResult:
    action: str  # created / consistent / evolved
    belief: BeliefItem | None = None
    evolution: CognitiveEvolutionItem | None = None


def _parse_json(raw: str) -> dict:
    cleaned = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if m:
        cleaned = m.group(1)
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


class EvolutionTracker:
    def __init__(self, llm: ChatModelProvider, repo: EvolutionRepo) -> None:
        self._llm = llm
        self._repo = repo

    async def record_or_evolve(
        self,
        *,
        user_id: UUID,
        topic: str,
        statement: str,
        source_memory_ids: list[str] | None = None,
    ) -> BeliefAnalysisResult:
        active_beliefs = await self._repo.list_beliefs(
            user_id, topic=topic, include_superseded=False, limit=5
        )
        if not active_beliefs:
            created = await self._repo.create_belief(
                BeliefItem(
                    user_id=user_id,
                    topic=topic,
                    statement=statement,
                    source_memory_ids=source_memory_ids or [],
                )
            )
            return BeliefAnalysisResult(action="created", belief=created)

        latest = active_beliefs[0]
        if latest.statement.strip() == statement.strip():
            return BeliefAnalysisResult(action="consistent", belief=latest)

        resp = await self._llm.chat(
            [
                ChatMessage(role="system", content=EVOLUTION_SYSTEM_PROMPT),
                ChatMessage(
                    role="user",
                    content=f"主题：{topic}\n【旧观点】：{latest.statement}\n【新表达】：{statement}",
                ),
            ],
            temperature=0.1,
        )
        parsed = _parse_json(resp.content)
        relation = parsed.get("relation", "consistent")
        if relation == "consistent":
            return BeliefAnalysisResult(action="consistent", belief=latest)

        new_stmt = str(parsed.get("new_statement") or statement).strip()
        reason = str(parsed.get("change_reason") or "用户在新对话中更新了原有观点").strip()
        conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.8))))

        new_belief = BeliefItem(
            user_id=user_id,
            topic=topic,
            statement=new_stmt,
            source_memory_ids=source_memory_ids or [],
            confidence=conf,
            status="disputed" if relation == "disputed" else "active",
        )
        saved_belief, evo = await self._repo.supersede_belief(
            latest.belief_id,
            new_belief,
            change_reason=reason,
            source_memory_ids=source_memory_ids or [],
            confidence=conf,
        )
        return BeliefAnalysisResult(action="evolved", belief=saved_belief, evolution=evo)
