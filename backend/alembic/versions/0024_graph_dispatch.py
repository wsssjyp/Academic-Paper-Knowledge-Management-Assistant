"""Allow durable projection tasks keyed by the paper identity."""

import sqlalchemy as sa
from alembic import op

from app.config import settings

revision = "0024_graph_dispatch"
down_revision = "0023_paper_experiments"
branch_labels = depends_on = None


def upgrade():
    schema = settings.postgres_schema
    op.alter_column("task_dispatches", "target_id", type_=sa.String(160), schema=schema)
    op.add_column("task_dispatches", sa.Column(
        "execution_attempts", sa.Integer(), nullable=False, server_default=sa.text("0"),
    ), schema=schema)


def downgrade():
    schema = settings.postgres_schema
    op.alter_column("task_dispatches", "target_id", type_=sa.String(36), schema=schema)
    op.drop_column("task_dispatches", "execution_attempts", schema=schema)
