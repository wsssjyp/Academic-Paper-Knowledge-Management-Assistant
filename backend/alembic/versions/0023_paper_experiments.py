"""Store extracted experiment records alongside paper tags."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from app.config import settings

revision = "0023_paper_experiments"
down_revision = "0022_parser_pipeline"
branch_labels = depends_on = None


def upgrade():
    op.add_column(
        "papers", sa.Column("experiments", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        schema=settings.postgres_schema,
    )


def downgrade():
    op.drop_column("papers", "experiments", schema=settings.postgres_schema)
