"""Persist write execution ownership before invoking business tools."""
from alembic import op
import sqlalchemy as sa
from app.models.orm import APP_SCHEMA

revision = "0016_tool_execution_claim"
down_revision = "0015_persistent_compile"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tool_operations", sa.Column("attempt_id", sa.String(36)), schema=APP_SCHEMA)
    op.add_column("tool_operations", sa.Column("started_at", sa.DateTime(timezone=True)), schema=APP_SCHEMA)


def downgrade():
    op.drop_column("tool_operations", "started_at", schema=APP_SCHEMA)
    op.drop_column("tool_operations", "attempt_id", schema=APP_SCHEMA)
