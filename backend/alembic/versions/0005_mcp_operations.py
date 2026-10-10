"""Persist MCP operations and bound approvals."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from app.config import settings

revision = "0005_mcp_operations"
down_revision = "0004_phase17_runtime"
branch_labels = None
depends_on = None

def upgrade() -> None:
    schema = settings.postgres_schema
    op.create_table("tool_operations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), sa.ForeignKey(f"{schema}.runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("execution_id", sa.String(200), nullable=False),
        sa.Column("call_id", sa.String(200), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("tool_name", sa.String(128), nullable=False),
        sa.Column("contract_version", sa.String(32), nullable=False),
        sa.Column("arguments", JSONB, nullable=False),
        sa.Column("arguments_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("result", JSONB), sa.Column("business_result_id", sa.String(200)),
        sa.Column("error", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)), schema=schema)
    op.create_index("ix_tool_operations_run_id", "tool_operations", ["run_id"], schema=schema)
    op.create_table("tool_approvals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("operation_id", sa.String(36), sa.ForeignKey(f"{schema}.tool_operations.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("arguments_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("approver_id", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)), schema=schema)

def downgrade() -> None:
    op.drop_table("tool_approvals", schema=settings.postgres_schema)
    op.drop_table("tool_operations", schema=settings.postgres_schema)
