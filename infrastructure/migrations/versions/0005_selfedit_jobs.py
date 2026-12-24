"""phase6: create selfedit_jobs for self-modification workflow records

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-24
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE selfedit_jobs (
            job_id        UUID PRIMARY KEY,
            request       TEXT NOT NULL,
            branch        VARCHAR(128) NOT NULL DEFAULT '',
            status        VARCHAR(32) NOT NULL DEFAULT 'pending',
            summary       TEXT NOT NULL DEFAULT '',
            changed_files JSONB NOT NULL DEFAULT '[]'::jsonb,
            test_log      TEXT NOT NULL DEFAULT '',
            error         TEXT NOT NULL DEFAULT '',
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute("CREATE INDEX idx_selfedit_jobs_created ON selfedit_jobs(created_at DESC)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS selfedit_jobs")
