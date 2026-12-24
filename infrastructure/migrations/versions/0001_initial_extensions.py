"""initial: enable pgvector and pg_trgm extensions

Revision ID: 0001
Revises:
Create Date: 2026-12-24

Phase 1 仅初始化扩展与 Alembic 版本表。
核心业务表（conversations/memories/beliefs 等）按 docs/database-design.md
在 Phase 2/3 以增量迁移引入，避免骨架阶段过度设计。
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
    op.execute("DROP EXTENSION IF EXISTS vector")
