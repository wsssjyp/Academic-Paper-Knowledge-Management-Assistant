"""Persist routing quarantine and terminal task diagnostics."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.config import settings

revision = "0021_task_routing"
down_revision = "0020_task_dispatch"
branch_labels = depends_on = None


def upgrade():
    schema = settings.postgres_schema
    op.add_column("task_dispatches", sa.Column("routing_blocked", sa.Boolean(),
                  server_default=sa.false(), nullable=False), schema=schema)
    op.add_column("task_dispatches", sa.Column("diagnostic", JSONB()), schema=schema)


def downgrade():
    schema = settings.postgres_schema
    op.drop_column("task_dispatches", "diagnostic", schema=schema)
    op.drop_column("task_dispatches", "routing_blocked", schema=schema)
