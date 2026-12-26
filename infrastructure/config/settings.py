"""配置加载模块。

原则（见 docs/deployment.md）：
- 所有密钥与模型端点必须外置，禁止在业务代码中硬编码。
- 优先读取环境变量，其次读取项目根目录 .env（容器内通过 env_file 注入 config/.env）。
- Settings 单例通过 lru_cache 缓存，测试可通过 cache_clear() 后重读环境变量。
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=["config/.env", ".env"],
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "personal-agent"
    environment: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"

    # 是否开放 FastAPI 自动文档（/docs、/redoc、/openapi.json）。
    # 默认关闭：公网部署时 Swagger UI 与 OpenAPI 会直接暴露全部接口结构、参数与模型定义，
    # 既方便攻击者摸清攻击面，其前端组件的历史问题也可能被利用构造反射型 XSS。
    # 本地调试确需看文档时，再显式设置环境变量 ENABLE_API_DOCS=true；线上 .env 不要开启。
    enable_api_docs: bool = False

    # 接口访问鉴权 Token（Bearer）。Phase 1 为单 Token 模式，后续可扩展多用户。
    agent_api_token: str = ""

    # 异步数据库连接串（asyncpg 驱动）。容器内主机名为 postgres。
    database_url: str = (
        "postgresql+asyncpg://agent:agent@localhost:5432/personal_agent"
    )

    # 模型服务密钥（通过环境变量注入，不入库、不入镜像、不入 Git）
    llm_api_key: str = ""
    embedding_api_key: str = ""

    # 备份加密口令（Phase 5 backup.sh/restore.sh 使用）
    backup_encryption_passphrase: str = ""
    self_review_interval_hours: int = 24


@lru_cache
def get_settings() -> Settings:
    return Settings()
