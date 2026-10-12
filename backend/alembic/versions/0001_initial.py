"""Create the initial application schema.

Revision ID: 0001_v2_initial
Revises:
Create Date: 2026-09-21
"""

from alembic import op
from sqlalchemy import func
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
    Base.metadata.create_all(bind=bind, tables=[table for table in Base.metadata.sorted_tables
        if table.name not in {"tool_operations", "tool_approvals",
            "workspace_projects", "workspace_versions", "workspace_materials", "workspace_sources",
            "workspace_candidates", "workspace_task_authorizations", "workspace_operations",
            "workspace_skills", "project_skill_bindings", "skill_sync_operations"}])
    op.execute(insert(User.__table__).values(id="default_user", display_name="Default User",
        created_at=func.now(), updated_at=func.now()).on_conflict_do_nothing(index_elements=["id"]))


def downgrade() -> None:
    """Drop all application tables while preserving the schemas."""
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)

