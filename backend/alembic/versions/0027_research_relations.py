"""Persist independently extracted source-backed research relations."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

from app.config import settings

revision = "0027_research_relations"
down_revision = "0026_graph_watermark"
branch_labels = depends_on = None


def upgrade():
    op.add_column("papers", sa.Column(
        "research_relations", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb"),
    ), schema=settings.postgres_schema)


def downgrade():
    op.drop_column("papers", "research_relations", schema=settings.postgres_schema)
