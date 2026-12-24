"""外置模型配置加载器（config/models.yaml）。

所有模型名称、Base URL、超时与重试策略均从 YAML 读取，
禁止在业务代码中硬编码模型信息。修改配置后重启或重载即可切换模型。
"""
from pathlib import Path
import os

import yaml
from pydantic import BaseModel, Field


class ChatEndpointConfig(BaseModel):
    provider: str = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    timeout: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=2, ge=0)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    enabled: bool = True


class ChatModelsConfig(BaseModel):
    primary: ChatEndpointConfig
    fallback: ChatEndpointConfig | None = None


class EmbeddingEndpointConfig(BaseModel):
    provider: str = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model: str = "text-embedding-3-small"
    dimensions: int = Field(default=1536, gt=0)


class EmbeddingModelsConfig(BaseModel):
    active: EmbeddingEndpointConfig


class ModelsConfig(BaseModel):
    chat: ChatModelsConfig
    embedding: EmbeddingModelsConfig | None = None


def load_models_config(path: str | Path | None = None) -> ModelsConfig:
    """加载模型配置 YAML，默认读取 MODELS_CONFIG_PATH 或 config/models.yaml。"""
    target = Path(path or os.getenv("MODELS_CONFIG_PATH", "config/models.yaml"))
    if not target.exists():
        raise FileNotFoundError(f"Models config file not found: {target}")
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    return ModelsConfig.model_validate(raw)


def save_models_config(cfg: ModelsConfig, path: str | Path | None = None) -> None:
    """将更新后的模型配置写回 YAML，使模型切换和本地降级开关持久生效。"""
    target = Path(path or os.getenv("MODELS_CONFIG_PATH", "config/models.yaml"))
    data = cfg.model_dump(exclude_none=True)
    target.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
