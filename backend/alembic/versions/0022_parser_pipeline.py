"""Durable bounded parser admissions, leases and recovery batches."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from app.config import settings

revision = "0022_parser_pipeline"
down_revision = "0021_task_routing"
branch_labels = depends_on = None


def upgrade():
    schema = settings.postgres_schema
    op.create_table("parse_admissions",
        sa.Column("upload_id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("limits", JSONB(), nullable=False),
        sa.Column("reserved_bytes", sa.BigInteger(), nullable=False),
        sa.Column("used_bytes", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)), schema=schema)
    op.create_index("ix_parse_admissions_status", "parse_admissions", ["status"], schema=schema)
    op.create_table("parse_leases",
        sa.Column("token", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("owner", sa.String(200), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retained", sa.Boolean(), nullable=False), schema=schema)
    op.create_index("ix_parse_leases_kind", "parse_leases", ["kind"], schema=schema)
    op.create_table("parse_batches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("upload_id", sa.String(36), sa.ForeignKey(f"{schema}.uploads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("task_id", sa.String(200)),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.String(36)),
        sa.Column("bytes_written", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("upload_id", "revision", "ordinal", name="uq_parse_batch_identity"), schema=schema)
    op.create_index("ix_parse_batches_upload", "parse_batches", ["upload_id"], schema=schema)


def downgrade():
    for table in ("parse_batches", "parse_leases", "parse_admissions"):
        op.drop_table(table, schema=settings.postgres_schema)
