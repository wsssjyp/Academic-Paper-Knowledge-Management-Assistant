"""Durable root task reservations; no historical data rewrite."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from app.config import settings
revision = "0019_run_budget"
down_revision = "0018_context_history"
branch_labels = depends_on = None
def upgrade():
    schema = settings.postgres_schema
    op.create_table("run_budget_calls", sa.Column("id", sa.String(200), primary_key=True),
        sa.Column("root_run_id", sa.String(36), sa.ForeignKey(f"{schema}.runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("payload", JSONB(), nullable=False), schema=schema)
    op.create_index("ix_run_budget_calls_root_run_id", "run_budget_calls", ["root_run_id"], schema=schema)
def downgrade():
    op.drop_table("run_budget_calls", schema=settings.postgres_schema)
