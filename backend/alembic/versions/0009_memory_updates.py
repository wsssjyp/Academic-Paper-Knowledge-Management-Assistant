"""Durable work notes and update ledger."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from app.config import settings

revision = "0009_memory_updates"
down_revision = "0008_conversation_memory"
branch_labels = None
depends_on = None


def upgrade():
    schema = settings.postgres_schema
    op.create_table("memory_documents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey(f"{schema}.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.String(36), sa.ForeignKey(f"{schema}.workspace_projects.id", ondelete="CASCADE")),
        sa.Column("path", sa.String(300), nullable=False), sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "path", name="uq_memory_document_path"), schema=schema)
    op.create_index("ix_memory_documents_user_id", "memory_documents", ["user_id"], schema=schema)
    op.create_table("memory_revisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey(f"{schema}.memory_documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False), sa.Column("content", sa.Text, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False), sa.Column("sections", JSONB, nullable=False),
        sa.Column("author", sa.String(32), nullable=False), sa.Column("sources", JSONB, nullable=False),
        sa.Column("status", sa.String(32), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("document_id", "revision", name="uq_memory_revision"), schema=schema)
    op.create_index("ix_memory_revisions_document_id", "memory_revisions", ["document_id"], schema=schema)
    op.create_table("memory_update_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey(f"{schema}.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.String(36), sa.ForeignKey(f"{schema}.workspace_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_event_id", sa.String(200), nullable=False), sa.Column("sources", JSONB, nullable=False),
        sa.Column("status", sa.String(32), nullable=False), sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("step", sa.String(32), nullable=False), sa.Column("error", sa.Text),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source_event_id", name="uq_memory_source_event"), schema=schema)
    for column in ("user_id", "project_id", "status"):
        op.create_index(f"ix_memory_update_jobs_{column}", "memory_update_jobs", [column], schema=schema)


def downgrade():
    for table in ("memory_update_jobs", "memory_revisions", "memory_documents"):
        op.drop_table(table, schema=settings.postgres_schema)
