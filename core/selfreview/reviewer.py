"""代码自审与咨询服务（Phase 7）。

- 自审：按模块分批让 LLM 阅读真实代码，输出结构化发现（严重程度/分类/文件/建议），
  汇总为可读报告并持久化。密钥文件（config/.env、TLS 私钥）永不进入审查上下文。
- 咨询：结合最新审查发现与用户点名文件的真实代码回答「这里设计合不合理」等问题。
"""
from dataclasses import dataclass, field
import json
import logging
import re
from pathlib import Path

from core.ports.llm import ChatMessage, ChatModelProvider

logger = logging.getLogger(__name__)

REVIEW_DIRS = ("apps", "core", "adapters", "infrastructure", "tests", "deployment/scripts", "trainer")
REVIEW_EXTENSIONS = {".py", ".html", ".css", ".js", ".sh", ".yml", ".yaml", ".toml"}
SKIP_PATH_PARTS = {"__pycache__", "certs", "data", "logs", "backups"}
MAX_FILE_CHARS = 20000
BATCH_CHARS = 15000
SEVERITIES = ("high", "medium", "low", "info")
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}

REVIEW_SYSTEM_PROMPT = """你是 Personal Agent 的代码审查员。请审查给定文件，输出严格 JSON（不要输出额外文本）：
{"findings": [{"severity": "high|medium|low|info", "category": "架构|安全|可维护性|性能|测试|部署", "file": "文件路径", "title": "一句话标题", "detail": "问题说明", "suggestion": "可执行的改进建议"}]}
重点检查：模块耦合与职责、鉴权与密钥安全、提示注入与权限边界、错误处理、重复逻辑、可测试性、性能热点、部署与回滚风险。没有实质问题就返回空数组，不要硬凑发现。"""

CONSULT_SYSTEM_PROMPT = """你是 Personal Agent 的代码自审顾问。基于【最新审查发现】与【相关代码】回答用户关于自身代码合理性的疑问：
- 引用具体文件路径与发现结论，明确回答「合理/不合理/部分合理」及理由；
- 给出可执行的改进建议与优先级，不要编造不存在的代码；
- 信息不足时明确说明你还需要看哪部分代码。"""


@dataclass
class ReviewOutcome:
    findings: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    report_md: str = ""
    batches: int = 0
    failed_batches: int = 0


def collect_review_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dirname in REVIEW_DIRS:
        base = root / dirname
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix not in REVIEW_EXTENSIONS:
                continue
            if any(part in SKIP_PATH_PARTS for part in p.parts):
                continue
            if p.name == ".env" or p.suffix == ".enc":
                continue
            files.append(p)
    return files


def chunk_files(root: Path, files: list[Path], batch_chars: int = BATCH_CHARS) -> list[list[Path]]:
    batches: list[list[Path]] = []
    current: list[Path] = []
    current_size = 0
    for p in files:
        try:
            size = min(p.stat().st_size, MAX_FILE_CHARS)
        except OSError:
            continue
        if current and current_size + size > batch_chars:
            batches.append(current)
            current = []
            current_size = 0
        current.append(p)
        current_size += size
    if current:
        batches.append(current)
    return batches


def normalize_finding(raw: dict, default_file: str = "") -> dict | None:
    if not isinstance(raw, dict):
        return None
    severity = str(raw.get("severity") or "low").lower()
    if severity not in SEVERITIES:
        severity = "low"
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    return {
        "severity": severity,
        "category": str(raw.get("category") or "可维护性")[:32],
        "file": str(raw.get("file") or default_file)[:256],
        "title": title[:200],
        "detail": str(raw.get("detail") or "")[:1000],
        "suggestion": str(raw.get("suggestion") or "")[:1000],
    }


def parse_findings_payload(raw: str) -> list[dict]:
    cleaned = (raw or "").strip()
    # 本地小模型经常在 JSON 前后加解释文字或写出尾随逗号，依次尝试：代码块内、整段、
    # 第一个 { 到最后一个 } 的子串，并自动去掉尾随逗号；都失败才抛出原始解析错误计失败批次
    candidates: list[str] = []
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if m:
        candidates.append(m.group(1))
    candidates.append(cleaned)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if 0 <= start < end:
        candidates.append(cleaned[start : end + 1])
    data = None
    last_exc: Exception | None = None
    for cand in candidates:
        for attempt in (cand, re.sub(r",\s*([}\]])", r"\1", cand)):
            try:
                data = json.loads(attempt)
                break
            except json.JSONDecodeError as exc:
                last_exc = exc
        if data is not None:
            break
    if data is None:
        raise last_exc or ValueError("no JSON findings payload")
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("findings") or data.get("issues") or []
    else:
        items = []
    out = []
    for item in items or []:
        normalized = normalize_finding(item)
        if normalized:
            out.append(normalized)
    return out


def build_report_md(findings: list[dict], summary: dict) -> str:
    lines = [
        "# Personal Agent 代码自审报告",
        "",
        f"- 审查文件批次：{summary.get('batches', 0)}（失败批次：{summary.get('failed_batches', 0)}）",
        f"- 发现总数：{len(findings)}（高 {summary.get('high', 0)} · 中 {summary.get('medium', 0)} · 低 {summary.get('low', 0)} · 信息 {summary.get('info', 0)}）",
        "",
    ]
    for f in findings:
        lines.append(f"## [{f['severity'].upper()}] {f['title']}")
        lines.append(f"- 文件：`{f['file']}` · 分类：{f['category']}")
        if f.get("detail"):
            lines.append(f"- 说明：{f['detail']}")
        if f.get("suggestion"):
            lines.append(f"- 建议：{f['suggestion']}")
        lines.append("")
    return "\n".join(lines)


class CodeReviewService:
    def __init__(self, llm: ChatModelProvider, workspace_root: str | Path) -> None:
        self._llm = llm
        self._root = Path(workspace_root)

    def _read_for_prompt(self, path: Path) -> str:
        rel = path.relative_to(self._root).as_posix() if path.is_relative_to(self._root) else str(path)
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return f"\n\n===== FILE: {rel} =====\n(无法读取)"
        if len(content) > MAX_FILE_CHARS:
            content = content[:MAX_FILE_CHARS] + "\n...（过长已截断）"
        return f"\n\n===== FILE: {rel} =====\n{content}"

    async def _notify_progress(self, on_progress, done, total, files, found) -> None:
        # 进度回写失败只记录日志，绝不能让审查主流程跟着一起崩掉
        if on_progress is None:
            return
        try:
            await on_progress(done, total, files, found)
        except Exception as exc:
            logger.warning("review progress callback failed type=%s", type(exc).__name__)

    async def review_codebase(self, on_progress=None) -> ReviewOutcome:
        files = collect_review_files(self._root)
        batches = chunk_files(self._root, files)
        findings: list[dict] = []
        failed = 0
        total_batches = len(batches)
        for idx, batch in enumerate(batches):
            rel_names = [
                p.relative_to(self._root).as_posix() if p.is_relative_to(self._root) else str(p)
                for p in batch
            ]
            await self._notify_progress(on_progress, idx, total_batches, rel_names, len(findings))
            context = "".join(self._read_for_prompt(p) for p in batch)
            try:
                resp = await self._llm.chat(
                    [
                        ChatMessage(role="system", content=REVIEW_SYSTEM_PROMPT),
                        ChatMessage(role="user", content=f"请审查以下文件：{context}"),
                    ],
                    temperature=0.1,
                )
                findings.extend(parse_findings_payload(resp.content))
            except Exception as exc:
                failed += 1
                logger.warning("review batch failed type=%s", type(exc).__name__)
            await self._notify_progress(on_progress, idx + 1, total_batches, rel_names, len(findings))

        findings.sort(key=lambda f: SEVERITY_ORDER.get(f["severity"], 99))
        summary: dict = {
            "batches": len(batches),
            "failed_batches": failed,
            "files_reviewed": len(files),
            "total": len(findings),
        }
        for sev in SEVERITIES:
            summary[sev] = sum(1 for f in findings if f["severity"] == sev)
        return ReviewOutcome(
            findings=findings,
            summary=summary,
            report_md=build_report_md(findings, summary),
            batches=len(batches),
            failed_batches=failed,
        )

    def build_consult_context(self, question: str, latest_findings: list[dict]) -> str:
        parts: list[str] = []
        if latest_findings:
            lines = []
            for idx, f in enumerate(latest_findings[:25], start=1):
                lines.append(f"{idx}. [{f.get('severity')}] {f.get('file')}：{f.get('title')} —— {f.get('suggestion')}")
            parts.append("【最新审查发现】\n" + "\n".join(lines))

        mentioned = re.findall(r"[A-Za-z0-9_./-]+\.(?:py|html|yml|yaml|sh|toml)", question)
        excerpt_files: list[Path] = []
        for name in mentioned:
            candidate = self._root / name
            if candidate.is_file() and candidate not in excerpt_files:
                excerpt_files.append(candidate)
        for f in latest_findings:
            if len(excerpt_files) >= 3:
                break
            fp = self._root / str(f.get("file") or "")
            if fp.is_file() and fp not in excerpt_files:
                excerpt_files.append(fp)

        excerpts = "".join(self._read_for_prompt(p) for p in excerpt_files)
        if excerpts:
            parts.append("【相关代码】" + excerpts[:25000])
        return "\n\n".join(parts)

    async def consult(self, question: str, latest_findings: list[dict]) -> str:
        context = self.build_consult_context(question, latest_findings)
        resp = await self._llm.chat(
            [
                ChatMessage(role="system", content=CONSULT_SYSTEM_PROMPT),
                ChatMessage(role="user", content=f"用户问题：{question}\n\n{context}"),
            ],
            temperature=0.3,
        )
        return resp.content
