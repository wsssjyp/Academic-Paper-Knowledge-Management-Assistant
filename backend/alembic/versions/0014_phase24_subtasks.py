"""Durable asynchronous child task queue."""
from alembic import op
from app.models.subtask import AgentSubtask

revision = "0014_phase24_subtasks"
down_revision = "0013_phase24_sandbox"
branch_labels = None
depends_on = None


def upgrade():
    AgentSubtask.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    AgentSubtask.__table__.drop(op.get_bind(), checkfirst=True)
