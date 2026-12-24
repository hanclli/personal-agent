"""测试共享夹具。

在任何应用模块被导入之前注入测试用环境变量，并清掉 Settings 缓存，
保证 get_settings() 在测试内读到的是测试 Token/连接串。
"""
import os

os.environ["AGENT_API_TOKEN"] = "test-token-phase1"
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://agent:agent@postgres:5432/personal_agent",
)

import pytest
from fastapi.testclient import TestClient

from infrastructure.config.settings import get_settings

get_settings.cache_clear()

from apps.api.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c
