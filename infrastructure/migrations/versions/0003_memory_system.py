"""phase3: create memories, memory_embeddings, episodes, user_profile_items, audit, and async_jobs

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-24
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "episodes",
        sa.Column("episode_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event_time_text", sa.String(64), nullable=False, server_default=""),
        sa.Column("topic", sa.String(128), nullable=False, server_default=""),
        sa.Column("participants", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("source_message_ids", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.8"),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    )
    op.create_index("idx_episodes_user_topic", "episodes", ["user_id", "topic"])

    op.execute(
        """
        CREATE TABLE memories (
            memory_id        UUID PRIMARY KEY,
            user_id          UUID NOT NULL REFERENCES users(user_id),
            memory_type      VARCHAR(32) NOT NULL
                             CHECK (memory_type IN (
                                 'episodic', 'semantic', 'preference',
                                 'intent', 'observation', 'inference', 'procedural'
                             )),
            topic            VARCHAR(128) NOT NULL DEFAULT '',
            content          TEXT NOT NULL,
            source_type      VARCHAR(32) NOT NULL
                             CHECK (source_type IN (
                                 'user_fact', 'user_subjective', 'ai_inference', 'user_confirmed'
                             )),
            source_reference JSONB NOT NULL DEFAULT '{}'::jsonb,
            confidence       REAL NOT NULL DEFAULT 0.8 CHECK (confidence >= 0 AND confidence <= 1),
            importance       REAL NOT NULL DEFAULT 0.5 CHECK (importance >= 0 AND importance <= 1),
            valid_from       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            valid_until      TIMESTAMPTZ NULL,
            status           VARCHAR(32) NOT NULL DEFAULT 'active'
                             CHECK (status IN (
                                 'active', 'pending_confirmation', 'superseded', 'disputed', 'deleted'
                             )),
            superseded_by    UUID NULL REFERENCES memories(memory_id),
            content_tsv      TSVECTOR GENERATED ALWAYS AS (
                                 to_tsvector('simple', coalesce(topic, '') || ' ' || content)
                             ) STORED,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_inference_source CHECK (
                memory_type <> 'inference' OR source_type = 'ai_inference'
            )
        )
        """
    )
    op.execute("CREATE INDEX idx_memories_user_status_type ON memories(user_id, status, memory_type)")
    op.execute("CREATE INDEX idx_memories_user_valid_from ON memories(user_id, valid_from DESC)")
    op.execute("CREATE INDEX idx_memories_tsv ON memories USING GIN(content_tsv)")
    op.execute("CREATE INDEX idx_memories_content_trgm ON memories USING GIN(content gin_trgm_ops)")

    op.execute(
        """
        CREATE TABLE memory_embeddings (
            embedding_id    UUID PRIMARY KEY,
            memory_id       UUID NOT NULL REFERENCES memories(memory_id) ON DELETE CASCADE,
            user_id         UUID NOT NULL REFERENCES users(user_id),
            embedding_model VARCHAR(128) NOT NULL,
            dimensions      INT NOT NULL,
            embedding       VECTOR NOT NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (memory_id, embedding_model)
        )
        """
    )
    op.execute("CREATE INDEX idx_memory_embeddings_user_model ON memory_embeddings(user_id, embedding_model)")

    op.create_table(
        "user_profile_items",
        sa.Column("profile_item_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("item_key", sa.String(128), nullable=False),
        sa.Column("item_value", postgresql.JSONB(), nullable=False),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("source_memory_ids", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.8"),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    )
    op.create_index("idx_profile_user_cat", "user_profile_items", ["user_id", "category", "status"])

    op.create_table(
        "memory_audit_logs",
        sa.Column("audit_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(32), nullable=False),
        sa.Column("before_snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("after_snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    )
    op.create_index("idx_audit_entity", "memory_audit_logs", ["entity_type", "entity_id", "created_at"])

    op.create_table(
        "async_jobs",
        sa.Column("job_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_type", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    )
    op.create_index("idx_async_jobs_poll", "async_jobs", ["status", "run_after"])


def downgrade() -> None:
    op.drop_table("async_jobs")
    op.drop_table("memory_audit_logs")
    op.drop_table("user_profile_items")
    op.drop_table("memory_embeddings")
    op.drop_table("memories")
    op.drop_table("episodes")
