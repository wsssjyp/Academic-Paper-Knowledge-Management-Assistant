"""Conversation history projection and replayable indexing jobs (feature off).

Frozen schema: no application model imports. No historical data is backfilled.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from app.config import settings

revision = "0018_context_history"
down_revision = "0017_structured_memory"
branch_labels = None
depends_on = None
SCHEMA = settings.postgres_schema


def upgrade():
    # Maintenance Runs have no synthetic user message. Normal Runs keep their
    # existing application-generated message identity.
    op.alter_column("runs", "user_message_id", existing_type=sa.String(36), nullable=True, schema=SCHEMA)
    op.create_table("context_history_sources",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("thread_id", sa.String(36), sa.ForeignKey(f"{SCHEMA}.threads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("subtask_id", sa.String(64), nullable=True),
        sa.Column("message_id", sa.String(200), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("review_status", sa.String(24), nullable=False),
        sa.Column("corrected_by", sa.String(200), nullable=True),
        sa.Column("locator", pg.JSONB(), nullable=False),
        sa.Column("source_time", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("thread_id", "message_id", "revision", name="uq_context_source_revision"), schema=SCHEMA)
    op.create_index("ix_context_source_scope", "context_history_sources", ["user_id", "thread_id", "status"], schema=SCHEMA)
    op.create_table("context_history_chunks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_id", sa.String(36), sa.ForeignKey(f"{SCHEMA}.context_history_sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("thread_id", sa.String(36), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("searchable", sa.Text(), nullable=False),
        sa.UniqueConstraint("source_id", "start_offset", name="uq_context_chunk_offset"), schema=SCHEMA)
    op.create_index("ix_context_chunk_scope", "context_history_chunks", ["user_id", "thread_id"], schema=SCHEMA)
    # pg_trgm works on Chinese fragments as well as English scientific terms.
    # The deployment role must be allowed to install this trusted extension.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
    quoted = SCHEMA.replace('"', '""')
    op.execute(f'CREATE INDEX ix_context_chunk_trigram ON "{quoted}".context_history_chunks USING gin (searchable public.gin_trgm_ops)')
    op.create_table("context_history_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("thread_id", sa.String(36), sa.ForeignKey(f"{SCHEMA}.threads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_id", sa.String(36), sa.ForeignKey(f"{SCHEMA}.context_history_sources.id", ondelete="CASCADE"), nullable=True),
        sa.Column("operation", sa.String(24), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("cursor", pg.JSONB(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source_id", "operation", name="uq_context_history_job"), schema=SCHEMA)
    # NULL source_id is reserved for one coverage/backfill journal per thread.
    op.create_index("uq_context_history_scope_job", "context_history_jobs", ["thread_id", "operation"],
        unique=True, schema=SCHEMA, postgresql_where=sa.text("source_id IS NULL"))


def downgrade():
    for table in ("context_history_jobs", "context_history_chunks", "context_history_sources"):
        op.drop_table(table, schema=SCHEMA)
    quoted = SCHEMA.replace('"', '""')
    op.execute(f'UPDATE "{quoted}".runs SET user_message_id = id WHERE user_message_id IS NULL')
    op.alter_column("runs", "user_message_id", existing_type=sa.String(36), nullable=False, schema=SCHEMA)
    # pg_trgm can be shared by other application indexes; retain the extension.
