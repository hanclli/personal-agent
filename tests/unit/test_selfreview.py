"""Phase 7 代码自审：分批、发现规范化、报告生成与咨询上下文单元测试。"""
import json
from pathlib import Path

import pytest

from core.ports.llm import ChatResponse
from core.selfreview.reviewer import (
    CodeReviewService,
    chunk_files,
    collect_review_files,
    normalize_finding,
    parse_findings_payload,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_chunk_files_respects_batch_cap(tmp_path):
    files = [_write(tmp_path / f"f{i}.py", "x" * 2000) for i in range(5)]
    batches = chunk_files(tmp_path, files, batch_chars=5000)
    assert len(batches) >= 2
    assert sum(len(b) for b in batches) == 5


def test_normalize_finding_drops_and_fixes():
    assert normalize_finding({"severity": "critical", "title": "坏标题"})["severity"] == "low"
    assert normalize_finding({"severity": "high"}) is None
    parsed = parse_findings_payload("```json\n{\"findings\": [{\"severity\": \"high\", \"title\": \"越权\", \"file\": \"a.py\"}]}\n```")
    assert parsed[0]["severity"] == "high"


def test_collect_excludes_secrets(tmp_path):
    _write(tmp_path / "core" / "a.py", "x = 1")
    _write(tmp_path / "config" / ".env", "SECRET=1")
    found = {p.relative_to(tmp_path).as_posix() for p in collect_review_files(tmp_path)}
    assert "core/a.py" in found
    assert all(".env" not in f for f in found)


class _StubReviewLLM:
    async def chat(self, messages, **kwargs):
        return ChatResponse(
            content=json.dumps(
                {
                    "findings": [
                        {"severity": "low", "category": "可维护性", "file": "core/a.py", "title": "低优先问题", "detail": "d", "suggestion": "s"},
                        {"severity": "high", "category": "安全", "file": "core/a.py", "title": "高优先风险", "detail": "d2", "suggestion": "s2"},
                    ]
                },
                ensure_ascii=False,
            )
        )


@pytest.mark.asyncio
async def test_review_codebase_aggregates_and_sorts(tmp_path):
    _write(tmp_path / "core" / "a.py", "x = 1")
    service = CodeReviewService(llm=_StubReviewLLM(), workspace_root=tmp_path)
    outcome = await service.review_codebase()
    assert outcome.summary["total"] == 2
    assert outcome.summary["high"] == 1
    assert outcome.findings[0]["severity"] == "high"
    assert "高优先风险" in outcome.report_md


def test_consult_context_includes_mentioned_file(tmp_path):
    _write(tmp_path / "core" / "editor.py", "class Editor: pass")
    service = CodeReviewService(llm=_StubReviewLLM(), workspace_root=tmp_path)
    ctx = service.build_consult_context(
        "core/editor.py 的设计合理吗？",
        [{"severity": "medium", "file": "core/editor.py", "title": "职责过重", "suggestion": "拆分"}],
    )
    assert "最新审查发现" in ctx
    assert "class Editor" in ctx


@pytest.mark.asyncio
async def test_review_progress_callback_exception_does_not_abort(tmp_path):
    _write(tmp_path / "core" / "a.py", "x = 1")
    calls = []

    async def bad_callback(done, total, files, found):
        calls.append(done)
        raise RuntimeError("progress store down")

    service = CodeReviewService(llm=_StubReviewLLM(), workspace_root=tmp_path)
    outcome = await service.review_codebase(on_progress=bad_callback)
    assert outcome.summary["total"] == 2
    assert calls


@pytest.mark.asyncio
async def test_review_progress_callback_receives_completed_batches(tmp_path):
    _write(tmp_path / "core" / "a.py", "x = 1")
    seen = []

    async def ok_callback(done, total, files, found):
        seen.append((done, total))

    service = CodeReviewService(llm=_StubReviewLLM(), workspace_root=tmp_path)
    outcome = await service.review_codebase(on_progress=ok_callback)
    assert outcome.summary["batches"] == 1
    assert seen == [(0, 1), (1, 1)]


def test_parse_findings_payload_tolerates_prose_and_trailing_commas():
    raw = '好的，这是审查结果：{"findings": [{"severity": "high", "title": "越权风险", "file": "core/a.py",}],} 希望对你有帮助'
    parsed = parse_findings_payload(raw)
    assert parsed[0]["title"] == "越权风险"
