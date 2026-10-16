"""Archive research conversations without rewriting existing history."""
from alembic import op
import sqlalchemy as sa
from app.config import settings
revision = "0011_phase22_chat"
down_revision = "0010_agent_state"
branch_labels = None
depends_on = None

def upgrade():
    # The historical initial migration uses current Base.metadata.create_all,
    # so fresh installs already contain additive model fields. Existing 0010
    # deployments still need this column; support both without rewriting data.
    columns = sa.inspect(op.get_bind()).get_columns("threads", schema=settings.postgres_schema)
    if "archived_at" not in {column["name"] for column in columns}:
        op.add_column("threads", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True), schema=settings.postgres_schema)

def downgrade():
    op.drop_column("threads", "archived_at", schema=settings.postgres_schema)
