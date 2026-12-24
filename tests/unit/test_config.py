"""配置加载与日志脱敏测试。"""
from infrastructure.config.settings import get_settings
from infrastructure.observability.logging import redact


def test_settings_loads_api_token_from_env():
    # conftest 已注入 AGENT_API_TOKEN=test-token-phase1
    assert get_settings().agent_api_token == "test-token-phase1"


def test_settings_has_default_database_url():
    url = get_settings().database_url
    assert url.startswith("postgresql+asyncpg://")
    assert "personal_agent" in url


def test_redact_masks_bearer_token():
    out = redact("Authorization: Bearer abc123secret")
    assert "abc123secret" not in out
    assert "***" in out


def test_redact_masks_key_value_secrets():
    out = redact("api_key=sk-live-123456, password=hunter2")
    assert "sk-live-123456" not in out
    assert "hunter2" not in out
    assert "***" in out


def test_redact_keeps_normal_message():
    msg = "user request completed in 12ms"
    assert redact(msg) == msg
