"""Persist the active Neo4j projection generation."""

import sqlalchemy as sa
from alembic import op

from app.config import settings

revision = "0025_graph_release"
down_revision = "0024_graph_dispatch"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "graph_release",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("active_generation", sa.String(32), nullable=False),
        sa.Column("previous_generation", sa.String(32)),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_graph_release_singleton"),
        schema=settings.postgres_schema,
    )


def downgrade():
    op.drop_table("graph_release", schema=settings.postgres_schema)
