"""Bearer Token 鉴权依赖测试。"""
import asyncio

import pytest
from fastapi import HTTPException

from apps.api.deps import require_bearer_token


def _run(coro):
    return asyncio.run(coro)


def test_valid_bearer_token_passes():
    token = _run(require_bearer_token(authorization="Bearer test-token-phase1"))
    assert token == "test-token-phase1"


def test_missing_authorization_rejected_401():
    with pytest.raises(HTTPException) as ei:
        _run(require_bearer_token(authorization=None))
    assert ei.value.status_code == 401


def test_invalid_token_rejected_401():
    with pytest.raises(HTTPException) as ei:
        _run(require_bearer_token(authorization="Bearer wrong-token"))
    assert ei.value.status_code == 401


def test_non_bearer_scheme_rejected_401():
    with pytest.raises(HTTPException) as ei:
        _run(require_bearer_token(authorization="Basic dGVzdA=="))
    assert ei.value.status_code == 401
