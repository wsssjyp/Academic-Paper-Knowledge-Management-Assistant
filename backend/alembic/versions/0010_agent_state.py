"""Run lifecycle audit revision and the new conversation graph default."""
from alembic import op
import sqlalchemy as sa
from app.config import settings
from app.agent.state.definitions import GRAPH_VERSION

revision = "0010_agent_state"
down_revision = "0009_memory_updates"
branch_labels = None
depends_on = None


def upgrade():
    schema = settings.postgres_schema
    op.add_column("runs", sa.Column("lifecycle_revision", sa.Integer(), nullable=False,
                                   server_default="0"), schema=schema)
    # Existing versions are unchanged and require the independent maintenance cutover.
    op.alter_column("threads", "graph_version", server_default=GRAPH_VERSION, schema=schema)


def downgrade():
    schema = settings.postgres_schema
    op.alter_column("threads", "graph_version", server_default="phase20-v1", schema=schema)
    op.drop_column("runs", "lifecycle_revision", schema=schema)
