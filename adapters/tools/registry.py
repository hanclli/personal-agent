"""受控外部工具注册表（Phase 6）。

安全原则：
- 所有外部工具必须显式注册并声明 permission_level（read_only / write / external_network）。
- 只有白名单允许的工具才可被调用，防止记忆内容或 Prompt Injection 触发未授权操作。
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable


class ToolPermissionError(PermissionError):
    pass


@dataclass
class ToolSpec:
    name: str
    description: str
    permission_level: str  # read_only / write / external_network
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class ToolRegistry:
    def __init__(self, *, allowed_levels: set[str] | None = None) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._allowed_levels = allowed_levels or {"read_only"}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def list_tools(self) -> list[dict]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "permission_level": t.permission_level,
                "allowed": t.permission_level in self._allowed_levels,
            }
            for t in self._tools.values()
        ]

    async def invoke(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        spec = self._tools.get(name)
        if spec is None:
            raise KeyError(f"Tool not registered: {name}")
        if spec.permission_level not in self._allowed_levels:
            raise ToolPermissionError(
                f"Tool '{name}' requires permission '{spec.permission_level}' which is not allowed"
            )
        return await spec.handler(args)


def build_default_tool_registry() -> ToolRegistry:
    registry = ToolRegistry(allowed_levels={"read_only"})

    async def _get_current_time(_args: dict[str, Any]) -> dict[str, Any]:
        return {"utc_now": datetime.now(timezone.utc).isoformat()}

    registry.register(
        ToolSpec(
            name="get_current_time",
            description="获取当前 UTC 时间（只读安全工具）",
            permission_level="read_only",
            handler=_get_current_time,
        )
    )
    return registry
