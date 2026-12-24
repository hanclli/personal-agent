"""API 依赖项：Bearer Token 鉴权。

Phase 1 为单 Token 模式（Settings.api_token），足够个人 Agent 使用。
后续如需多用户，可在此扩展为用户表查询 + 角色校验，业务路由无需改动。
"""
import secrets

from fastapi import Header, HTTPException

from infrastructure.config.settings import get_settings


async def require_bearer_token(
    authorization: str | None = Header(default=None),
) -> str:
    """校验请求头 Authorization: Bearer <token>。

    - 未配置 api_token 时返回 503，避免在无鉴权状态下裸奔对外提供服务。
    - Token 使用 secrets.compare_digest 常量时间比较，防时序攻击。
    """
    expected = get_settings().agent_api_token
    if not expected:
        raise HTTPException(status_code=503, detail="API token is not configured")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    presented = authorization[7:].strip()
    if not secrets.compare_digest(presented, expected):
        raise HTTPException(status_code=401, detail="Invalid Bearer token")
    return presented
