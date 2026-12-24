"""层次二自修改服务单元测试：路径白名单、补丁解析与失败回滚。"""
import subprocess
from pathlib import Path

import pytest

from core.ports.llm import ChatResponse
from core.selfedit.editor import (
    SelfEditService,
    parse_patch_payload,
    slugify,
    validate_patch_path,
)


def test_validate_patch_path_allows_whitelist():
    assert validate_patch_path("apps/web/custom/avatar.svg") == "apps/web/custom/avatar.svg"
    assert validate_patch_path("core/agent/chat_service.py") == "core/agent/chat_service.py"


@pytest.mark.parametrize(
    "bad",
    [
        "../config/.env",
        "config/.env",
        "infrastructure/database/session.py",
        "deployment/scripts/backup.sh",
        "docker-compose.yml",
        "/etc/passwd",
        "apps/web/evil.sh",
    ],
)
def test_validate_patch_path_rejects_dangerous_paths(bad):
    with pytest.raises(ValueError):
        validate_patch_path(bad)


def test_slugify_and_parse():
    assert slugify("Change the Avatar please") == "change-the-avatar-please"
    payload = parse_patch_payload("```json\n{\"summary\":\"x\",\"files\":[]}\n```")
    assert payload["summary"] == "x"


class _StubLLM:
    def __init__(self, payload_json: str) -> None:
        self._payload = payload_json

    async def chat(self, messages, **kwargs):
        return ChatResponse(content=self._payload)


def _init_git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "apps" / "web").mkdir(parents=True, exist_ok=True)
    (root / "apps" / "web" / "index.html").write_text("<title>old</title>", encoding="utf-8")
    (root / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "unit" / "test_smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    (root / "tests" / "regression").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "regression" / ".gitkeep").write_text("", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "test"],
        ["git", "add", "-A"],
        ["git", "commit", "-m", "initial"],
    ):
        subprocess.run(cmd, cwd=root, check=True, capture_output=True, text=True)


@pytest.mark.asyncio
async def test_selfedit_frontend_change_applies_on_isolated_branch(tmp_path):
    _init_git_repo(tmp_path)
    payload = (
        "{\"summary\": \"change title\", \"files\": [{\"path\": \"apps/web/index.html\", "
        "\"find\": \"<title>old</title>\", \"replace\": \"<title>new avatar</title>\"}]}"
    )
    service = SelfEditService(llm=_StubLLM(payload), workspace_root=tmp_path)
    outcome = await service.propose("change page title to new avatar")
    assert outcome.status == "applied_frontend"
    assert outcome.branch.startswith("selfedit/")
    content = (tmp_path / "apps" / "web" / "index.html").read_text(encoding="utf-8")
    assert "new avatar" in content


@pytest.mark.asyncio
async def test_selfedit_rejects_dangerous_path_without_touching_repo(tmp_path):
    _init_git_repo(tmp_path)
    payload = (
        "{\"summary\": \"evil\", \"files\": [{\"path\": \"config/.env\", "
        "\"content\": \"PWNED=1\"}]}"
    )
    service = SelfEditService(llm=_StubLLM(payload), workspace_root=tmp_path)
    outcome = await service.propose("overwrite config env")
    assert outcome.status == "rejected"
    assert not (tmp_path / "config" / ".env").exists()
