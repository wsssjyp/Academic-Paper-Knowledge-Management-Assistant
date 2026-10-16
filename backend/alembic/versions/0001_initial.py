"""Create the initial application schema.

Revision ID: 0001_v2_initial
Revises:
Create Date: 2026-09-21
"""

from alembic import op
from sqlalchemy import MetaData, Table, UniqueConstraint, Index, func
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.models.orm import Base, User


revision = "0001_v2_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create app and LangGraph schemas and all application tables."""
    op.execute(f'CREATE SCHEMA IF NOT EXISTS "{settings.postgres_schema}"')
    op.execute(f'CREATE SCHEMA IF NOT EXISTS "{settings.langgraph_schema}"')
    bind = op.get_bind()
    # Later migrations own these tables; current ORM metadata also includes them.
    excluded = {"tool_operations", "tool_approvals",
            "workspace_projects", "workspace_versions", "workspace_materials", "workspace_sources",
            "workspace_candidates", "workspace_task_authorizations", "workspace_operations",
            "workspace_drafts", "workspace_draft_revisions", "workspace_imports",
            "workspace_skills", "project_skill_bindings", "skill_sync_operations",
            "memory_documents", "memory_revisions", "memory_update_jobs"}
    future_columns = {
        "threads": {"project_id", "graph_version", "active_run_id", "next_run_sequence"},
        "runs": {"queue_sequence", "idempotency_key", "user_message_id", "checkpoint_id", "lifecycle_revision"},
    }
    # Freeze the initial tables' shape rather than creating future migration columns.
    # In particular the phase-20 project FK must not reference a table introduced in 0006.
    initial = MetaData()
    for source in Base.metadata.tables.values():
        if source.name in excluded:
            continue
        omitted = future_columns.get(source.name, set())
        table = Table(source.name, initial,
            *(column._copy() for column in source.columns if column.name not in omitted),
            schema=source.schema)
        for constraint in source.constraints:
            if (isinstance(constraint, UniqueConstraint)
                    and not any(column.name in omitted for column in constraint.columns)
                    and not getattr(constraint, "_column_flag", False)):
                table.append_constraint(UniqueConstraint(
                    *(column.name for column in constraint.columns), name=constraint.name))
        for index in source.indexes:
            if not any(column.name in omitted for column in index.columns) and not getattr(index, "_column_flag", False):
                Index(index.name, *(table.c[column.name] for column in index.columns), unique=index.unique)
    initial.create_all(bind=bind)
    op.execute(insert(User.__table__).values(id="default_user", display_name="Default User",
        created_at=func.now(), updated_at=func.now()).on_conflict_do_nothing(index_elements=["id"]))


def downgrade() -> None:
    """Drop all application tables while preserving the schemas."""
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)

