"""自修改代码服务（层次二：Git 分支隔离 + pytest 门禁 + 失败自动回滚）。

安全边界：
- 仅允许修改白名单目录：apps/、core/、adapters/、tests/、trainer/
- 严禁修改：config/、data/、logs/、backups/、deployment/scripts/、.env、TLS 私钥、迁移与部署配置
- 补丁必须通过 pytest 门禁后才允许提交；失败即回复滚并删除分支
- 后端改动只生成 ready_to_deploy 状态，真正的重建部署由宿主机 deployment/scripts/selfedit-deploy.sh 执行
  （带健康检查失败自动回滚），避免在容器内持有 docker.sock
"""
from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from core.ports.llm import ChatMessage, ChatModelProvider

WHITELIST_PREFIXES = ("apps/", "core/", "adapters/", "tests/", "trainer/")
DENY_SUBSTRINGS = (
    ".env",
    "server.key",
    "docker-compose",
    "Dockerfile",
    "deployment/scripts",
    "/migrations/",
    ".git/",
)
MAX_FILES = 5
MAX_CONTENT_CHARS = 60000
MAX_PROMPT_CHARS = 30000

SYSTEM_PROMPT = """你是 Personal Agent 的自我代码编辑器。根据用户需求和给定的现有文件内容，输出需要修改的文件补丁，严格输出 JSON（不要输出任何额外文本）。

规则：
1. 仅允许修改这些目录下的文件：apps/、core/、adapters/、tests/、trainer/
2. 修改已有大文件（如 apps/web/index.html）时优先使用精确替换模式：{"path": "...", "find": "原文字符串（必须在文件中恰好出现一次）", "replace": "新字符串"}
3. 新建文件或修改小文件时使用完整写入模式：{"path": "...", "content": "完整文件内容"}
4. 保持现有 API 接口与导入兼容，不要引入新依赖，不要输出密钥，不要修改配置与部署文件。
5. 输出格式：
{"summary": "一句话说明改动", "files": [{"path": "apps/web/custom/avatar.svg", "content": "..."}]}
"""


def slugify(text: str) -> str:
    ascii_text = re.sub(r"[^a-zA-Z0-9-]+", "-", text.lower()).strip("-")
    parts = [p for p in ascii_text.split("-") if len(p) >= 3][:4]
    slug = "-".join(parts)[:40].strip("-")
    if slug:
        return slug
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return f"change-{digest}"


def validate_patch_path(raw_path: str) -> str:
    path = (raw_path or "").strip().replace("\\", "/")
    p = PurePosixPath(path)
    if p.is_absolute() or ".." in p.parts or not path:
        raise ValueError(f"invalid path: {raw_path}")
    for bad in DENY_SUBSTRINGS:
        if bad in path:
            raise ValueError(f"path is denied: {raw_path}")
    if not any(path.startswith(prefix) for prefix in WHITELIST_PREFIXES):
        raise ValueError(f"path not in whitelist: {raw_path}")
    if path.endswith(".sh"):
        raise ValueError(f"shell scripts cannot be self-edited: {raw_path}")
    return path


def parse_patch_payload(raw: str) -> dict:
    cleaned = (raw or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if m:
        cleaned = m.group(1)
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("LLM payload is not a JSON object")
    return data


@dataclass
class SelfEditOutcome:
    status: str
    branch: str = ""
    summary: str = ""
    changed_files: list[str] = field(default_factory=list)
    test_log: str = ""
    error: str = ""


class GitWorkspace:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def git(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        key = Path("/root/.ssh/id_ed25519")
        if key.exists():
            env["GIT_SSH_COMMAND"] = (
                "ssh -i /root/.ssh/id_ed25519 -o StrictHostKeyChecking=accept-new -o BatchMode=yes"
            )
        return subprocess.run(
            ["git", "-c", f"safe.directory={self.root}", "-c", "user.name=personal-agent-selfedit", "-c", "user.email=selfedit@personal-agent.local", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )

    def current_branch(self) -> str:
        res = self.git("branch", "--show-current")
        return res.stdout.strip() if res.returncode == 0 else "main"

    def clean_worktree(self) -> None:
        self.git("checkout", "-f", "HEAD")
        self.git("clean", "-fd", "apps", "core", "adapters", "tests", "trainer")
        self.git("restore", "--staged", "--worktree", "--", "apps", "core", "adapters", "tests", "trainer")


class SelfEditService:
    def __init__(
        self,
        llm: ChatModelProvider,
        workspace_root: str | Path,
        *,
        test_timeout: int = 180,
    ) -> None:
        self._llm = llm
        self._ws = GitWorkspace(workspace_root)
        self._test_timeout = test_timeout

    def _select_context(self, request_text: str) -> str:
        root = self._ws.root
        keywords = {"页面", "形象", "头像", "UI", "样式", "界面", "主题", "颜色"}
        want_web = any(k.lower() in request_text.lower() for k in keywords)
        candidates: list[Path] = []
        for prefix in WHITELIST_PREFIXES:
            base = root / prefix
            if not base.exists():
                continue
            for p in base.rglob("*"):
                if p.is_file() and p.suffix in {".py", ".html", ".css", ".svg", ".js"}:
                    if "__pycache__" not in p.parts:
                        candidates.append(p)

        def rel(p: Path) -> str:
            return p.relative_to(root).as_posix()

        candidates.sort(key=lambda p: (0 if want_web and rel(p).startswith("apps/web") else 1, len(str(p))))
        chunks: list[str] = []
        total = 0
        for p in candidates:
            try:
                content = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            block = f"\n\n===== FILE: {rel(p)} =====\n{content}"
            if total + len(block) > MAX_PROMPT_CHARS:
                continue
            chunks.append(block)
            total += len(block)
        return "".join(chunks)

    def _validate_and_prepare(self, files: list) -> list[tuple[str, str]]:
        prepared: list[tuple[str, str]] = []
        for entry in files:
            if not isinstance(entry, dict):
                raise ValueError("patch entry must be an object")
            rel = validate_patch_path(str(entry.get("path") or ""))
            target = self._ws.root / rel
            if "content" in entry:
                content = str(entry["content"])
                if len(content) > MAX_CONTENT_CHARS:
                    raise ValueError(f"content too large: {rel}")
                prepared.append((rel, content))
            elif "find" in entry and "replace" in entry:
                if not target.exists():
                    raise ValueError(f"replace target does not exist: {rel}")
                current = target.read_text(encoding="utf-8")
                find_text = str(entry["find"])
                if current.count(find_text) != 1:
                    raise ValueError(f"find text must occur exactly once: {rel}")
                prepared.append((rel, current.replace(find_text, str(entry["replace"]))))
            else:
                raise ValueError(f"patch entry requires content or find/replace: {rel}")
        return prepared

    def _run_tests(self) -> tuple[int, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self._ws.root)
        env["AGENT_API_TOKEN"] = env.get("AGENT_API_TOKEN") or "test-token-phase1"
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/unit", "tests/regression", "-q"],
            cwd=str(self._ws.root),
            capture_output=True,
            text=True,
            timeout=self._test_timeout,
            env=env,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, output[-4000:]

    async def propose(self, request_text: str) -> SelfEditOutcome:
        ws = self._ws
        previous_branch = ws.current_branch()
        dirty = ws.git("status", "--porcelain", "--", "apps", "core", "adapters", "tests", "trainer")
        if dirty.returncode == 0 and dirty.stdout.strip():
            return SelfEditOutcome(status="dirty_worktree", error="workspace has uncommitted changes in whitelist dirs: " + dirty.stdout.strip()[:500])
        context = self._select_context(request_text)
        user_prompt = f"用户需求：{request_text}\n\n现有代码上下文：{context}"

        try:
            resp = await self._llm.chat(
                [
                    ChatMessage(role="system", content=SYSTEM_PROMPT),
                    ChatMessage(role="user", content=user_prompt),
                ],
                temperature=0.2,
            )
            payload = parse_patch_payload(resp.content)
        except Exception as exc:
            return SelfEditOutcome(
                status="llm_parse_failed", error=f"{type(exc).__name__}: {exc}"
            )

        files = payload.get("files") or []
        summary = str(payload.get("summary") or request_text)[:300]
        if not files or len(files) > MAX_FILES:
            return SelfEditOutcome(
                status="rejected", error=f"files count invalid: {len(files)}"
            )

        try:
            prepared = self._validate_and_prepare(files)
        except ValueError as exc:
            return SelfEditOutcome(status="rejected", error=str(exc))

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        branch = f"selfedit/{stamp}-{slugify(request_text)}"
        res = ws.git("checkout", "-b", branch)
        if res.returncode != 0:
            return SelfEditOutcome(
                status="git_failed",
                branch=branch,
                error=(res.stderr or res.stdout)[:1000],
            )

        for rel, content in prepared:
            target = ws.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        try:
            code, test_log = self._run_tests()
        except subprocess.TimeoutExpired:
            code, test_log = -1, "pytest timeout"

        if code != 0:
            ws.clean_worktree()
            ws.git("checkout", previous_branch)
            ws.git("branch", "-D", branch)
            return SelfEditOutcome(
                status="tests_failed_rolled_back",
                branch=branch,
                summary=summary,
                changed_files=[rel for rel, _ in prepared],
                test_log=test_log,
                error="pytest gate failed; changes rolled back and branch deleted",
            )

        existing_dirs = [d for d in ("apps", "core", "adapters", "tests", "trainer") if (ws.root / d).exists()]
        if existing_dirs:
            ws.git("add", *existing_dirs)
        commit = ws.git("commit", "-m", f"selfedit: {summary[:80]}")
        if commit.returncode != 0:
            ws.clean_worktree()
            ws.git("checkout", previous_branch)
            ws.git("branch", "-D", branch)
            return SelfEditOutcome(
                status="git_failed",
                branch=branch,
                summary=summary,
                test_log=test_log,
                error=(commit.stderr or commit.stdout)[:1000],
            )

        pushed = False
        origin = ws.git("remote", "get-url", "origin")
        if origin.returncode == 0:
            push = ws.git("push", "-u", "origin", branch, timeout=60)
            pushed = push.returncode == 0

        frontend_only = all(rel.startswith("apps/web/") for rel, _ in prepared)
        return SelfEditOutcome(
            status="applied_frontend" if frontend_only else "ready_to_deploy",
            branch=branch if pushed else f"{branch} (committed locally; push pending)",
            summary=summary,
            changed_files=[rel for rel, _ in prepared],
            test_log=test_log,
        )
