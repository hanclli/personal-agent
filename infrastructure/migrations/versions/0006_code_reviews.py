"""phase7: create code_reviews table for periodic self-review reports

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-24
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE code_reviews (
            review_id   UUID PRIMARY KEY,
            trigger     VARCHAR(32) NOT NULL DEFAULT 'manual',
            status      VARCHAR(32) NOT NULL DEFAULT 'pending',
            summary     JSONB NOT NULL DEFAULT '{}'::jsonb,
            findings    JSONB NOT NULL DEFAULT '[]'::jsonb,
            report_md   TEXT NOT NULL DEFAULT '',
            error       TEXT NOT NULL DEFAULT '',
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute("CREATE INDEX idx_code_reviews_created ON code_reviews(created_at DESC)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS code_reviews")
