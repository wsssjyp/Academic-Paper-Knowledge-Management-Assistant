"""Track the paper-change watermark used to verify projection releases."""

import sqlalchemy as sa
from alembic import op

from app.config import settings

revision = "0026_graph_watermark"
down_revision = "0025_graph_release"
branch_labels = depends_on = None


def upgrade():
    schema = settings.postgres_schema
    op.add_column("graph_release", sa.Column(
        "change_sequence", sa.BigInteger(), nullable=False, server_default=sa.text("0"),
    ), schema=schema)
    op.add_column("graph_release", sa.Column("verified_generation", sa.String(32)), schema=schema)
    op.add_column("graph_release", sa.Column("verified_sequence", sa.BigInteger()), schema=schema)


def downgrade():
    for column in ("verified_sequence", "verified_generation", "change_sequence"):
        op.drop_column("graph_release", column, schema=settings.postgres_schema)
