"""Phase 6 高级能力单元测试：受控工具权限隔离与训练数据集导出。"""
import json
from pathlib import Path
import pytest

from adapters.tools.registry import (
    ToolPermissionError,
    ToolSpec,
    build_default_tool_registry,
)
from trainer.export_dataset import build_sft_jsonl


@pytest.mark.asyncio
async def test_tool_registry_allows_read_only_and_blocks_write():
    reg = build_default_tool_registry()
    res = await reg.invoke("get_current_time", {})
    assert "utc_now" in res

    async def _danger(_args):
        return {"ok": True}

    reg.register(
        ToolSpec(
            name="delete_files",
            description="危险写操作",
            permission_level="write",
            handler=_danger,
        )
    )
    with pytest.raises(ToolPermissionError):
        await reg.invoke("delete_files", {})


def test_trainer_export_dataset(tmp_path: Path):
    src = tmp_path / "export.json"
    src.write_text(
        json.dumps(
            {"episodes": [{"title": "京都旅行", "description": "清晨在鸭川边散步"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out = build_sft_jsonl(src, tmp_path / "out")
    lines = out.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert "京都旅行" in lines[0]
