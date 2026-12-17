"""Durable ingestion and task dispatch."""
from alembic import op
import sqlalchemy as sa
from app.config import settings

revision = "0020_task_dispatch"
down_revision = "0019_run_budget"
branch_labels = depends_on = None


def upgrade():
    schema = settings.postgres_schema
    op.create_table(
        "ingestion_jobs",
        sa.Column("upload_id", sa.String(36),
                  sa.ForeignKey(f"{schema}.uploads.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_code", sa.String(64)),
        schema=schema,
    )
    # Mark this generated name so SQLAlchemy can hash/truncate it for long
    # isolated schemas. Short existing deployment names remain unchanged.
    op.create_index(op.f(f"ix_{schema}_ingestion_jobs_status"), "ingestion_jobs", ["status"], schema=schema)
    op.create_table(
        "task_dispatches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=False),
        sa.Column("checkpoint_id", sa.String(64)),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("failures", sa.Integer, nullable=False),
        schema=schema,
    )
    op.create_index("uq_task_dispatch_pending", "task_dispatches", ["kind", "target_id"],
                    unique=True, postgresql_where=sa.text("consumed_at IS NULL"), schema=schema)
    op.create_index("ix_task_dispatch_due", "task_dispatches", ["next_at"], schema=schema)


def downgrade():
    op.drop_table("task_dispatches", schema=settings.postgres_schema)
    op.drop_table("ingestion_jobs", schema=settings.postgres_schema)
