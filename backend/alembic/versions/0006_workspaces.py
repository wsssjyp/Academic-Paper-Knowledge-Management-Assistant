"""Persistent writing workspace schema.

Revision ID: 0006_workspaces
Revises: 0005_mcp_operations
"""
from alembic import op
from app.models.orm import Base
from app.models import workspace  # noqa: F401

revision = "0006_workspaces"
down_revision = "0005_mcp_operations"
branch_labels = None
depends_on = None
TABLES = {"workspace_projects", "workspace_versions", "workspace_materials", "workspace_sources", "workspace_candidates", "workspace_task_authorizations", "workspace_operations"}

def upgrade():
    Base.metadata.create_all(bind=op.get_bind(), tables=[table for table in Base.metadata.sorted_tables if table.name in TABLES], checkfirst=False)

def downgrade():
    Base.metadata.drop_all(bind=op.get_bind(), tables=[table for table in Base.metadata.sorted_tables if table.name in TABLES], checkfirst=False)
