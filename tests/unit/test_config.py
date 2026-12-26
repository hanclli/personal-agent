"""配置加载与日志脱敏测试。"""
from infrastructure.config.settings import Settings, get_settings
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


def test_api_docs_disabled_by_default(monkeypatch):
    # 未设置 ENABLE_API_DOCS 时必须默认关闭，避免新部署漏配变量就把 Swagger 暴露到公网。
    monkeypatch.delenv("ENABLE_API_DOCS", raising=False)
    assert Settings(_env_file=None).enable_api_docs is False


def test_api_docs_can_be_enabled_explicitly(monkeypatch):
    # 本地调试需要看文档时可显式开启；该开关只应在受控的本地环境使用。
    monkeypatch.setenv("ENABLE_API_DOCS", "true")
    assert Settings(_env_file=None).enable_api_docs is True
