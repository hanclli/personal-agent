"""数据库会话与就绪检查。

- 使用 SQLAlchemy 2.x 异步引擎 + asyncpg。
- Base 为所有 ORM 模型的声明基类，Alembic 以它为 target_metadata。
- check_database() 供 /ready 探活：只做连接与扩展存在性检查，不做重查询。
"""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from infrastructure.config.settings import get_settings


class Base(DeclarativeBase):
    pass


def _create_engine():
    return create_async_engine(
        get_settings().database_url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=10,
    )


engine = _create_engine()
async_session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncSession:
    """FastAPI 依赖：每请求一个会话，请求结束自动归还连接池。"""
    async with async_session_factory() as session:
        yield session


async def check_database() -> dict:
    """就绪检查：返回 DB 连通性与 pgvector 扩展是否已启用。"""
    result = {"connected": False, "pgvector_enabled": False}
    async with async_session_factory() as session:
        await session.execute(text("SELECT 1"))
        result["connected"] = True
        row = await session.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        )
        result["pgvector_enabled"] = row.first() is not None
    return result
