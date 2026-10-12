"""Conversation checkpoint identity and durable serial run queue."""
from alembic import op
import sqlalchemy as sa
from app.config import settings

revision = "0008_conversation_memory"
down_revision = "0007_workspace_skills"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = settings.postgres_schema
    op.add_column("threads", sa.Column("project_id", sa.String(36), nullable=True), schema=schema)
    op.create_foreign_key("fk_threads_project_id", "threads", "workspace_projects",
        ["project_id"], ["id"], source_schema=schema, referent_schema=schema, ondelete="RESTRICT")
    op.create_index("ix_threads_project_id", "threads", ["project_id"], schema=schema)
    # Existing conversations require the explicit maintenance cutover; never reuse old runs.
    op.add_column("threads", sa.Column("graph_version", sa.String(40), nullable=False, server_default="legacy"), schema=schema)
    op.alter_column("threads", "graph_version", server_default="phase20-v1", schema=schema)
    op.add_column("threads", sa.Column("active_run_id", sa.String(36), nullable=True), schema=schema)
    op.add_column("threads", sa.Column("next_run_sequence", sa.BigInteger(), nullable=False, server_default="1"), schema=schema)
    op.add_column("runs", sa.Column("queue_sequence", sa.BigInteger(), nullable=True), schema=schema)
    op.add_column("runs", sa.Column("idempotency_key", sa.String(200), nullable=True), schema=schema)
    op.add_column("runs", sa.Column("user_message_id", sa.String(36), nullable=True), schema=schema)
    op.add_column("runs", sa.Column("checkpoint_id", sa.String(200), nullable=True), schema=schema)
    op.execute(sa.text(f'WITH ranked AS (SELECT id, row_number() OVER (PARTITION BY thread_id ORDER BY created_at, id) AS seq FROM "{schema}".runs) UPDATE "{schema}".runs AS r SET queue_sequence = ranked.seq, user_message_id = r.id FROM ranked WHERE r.id = ranked.id'))
    op.execute(sa.text(f'UPDATE "{schema}".threads AS t SET next_run_sequence = COALESCE((SELECT max(queue_sequence) + 1 FROM "{schema}".runs WHERE thread_id = t.id), 1)'))
    op.alter_column("runs", "queue_sequence", nullable=False, schema=schema)
    op.alter_column("runs", "user_message_id", nullable=False, schema=schema)
    op.create_unique_constraint("uq_runs_thread_idempotency", "runs", ["thread_id", "idempotency_key"], schema=schema)
    op.create_unique_constraint("uq_runs_thread_queue_sequence", "runs", ["thread_id", "queue_sequence"], schema=schema)


def downgrade() -> None:
    schema = settings.postgres_schema
    for name in ("uq_runs_thread_queue_sequence", "uq_runs_thread_idempotency"):
        op.drop_constraint(name, "runs", type_="unique", schema=schema)
    for name in ("checkpoint_id", "user_message_id", "idempotency_key", "queue_sequence"):
        op.drop_column("runs", name, schema=schema)
    op.drop_index("ix_threads_project_id", table_name="threads", schema=schema)
    op.drop_constraint("fk_threads_project_id", "threads", type_="foreignkey", schema=schema)
    for name in ("next_run_sequence", "active_run_id", "graph_version", "project_id"):
        op.drop_column("threads", name, schema=schema)
