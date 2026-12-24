"""外置模型配置加载与切换测试。"""
from infrastructure.config.models_config import load_models_config


def test_load_default_models_config():
    cfg = load_models_config("config/models.example.yaml")
    assert cfg.chat.primary.provider == "openai_compatible"
    assert cfg.chat.primary.model == "gpt-4o-mini"
    assert cfg.chat.fallback is not None
    assert cfg.chat.fallback.provider == "ollama"


def test_switch_model_via_yaml_file(tmp_path):
    custom = tmp_path / "models.yaml"
    custom.write_text(
        """
chat:
  primary:
    provider: vllm
    base_url: "http://127.0.0.1:8001/v1"
    model: "Qwen2.5-7B-Instruct"
    timeout: 30
    max_retries: 1
""",
        encoding="utf-8",
    )
    cfg = load_models_config(custom)
    assert cfg.chat.primary.provider == "vllm"
    assert cfg.chat.primary.model == "Qwen2.5-7B-Instruct"
    assert cfg.chat.fallback is None
