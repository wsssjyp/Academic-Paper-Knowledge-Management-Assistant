"""Immutable workspace skills and activation recovery journal."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from app.config import settings

revision = "0007_workspace_skills"
down_revision = "0006_workspaces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = settings.postgres_schema
    op.create_table("workspace_skills",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey(f"{schema}.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False), sa.Column("version", sa.String(80), nullable=False),
        sa.Column("status", sa.String(32), nullable=False), sa.Column("manifest", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "name", "version", name="uq_workspace_skill_release"), schema=schema)
    op.create_index("ix_workspace_skills_user_id", "workspace_skills", ["user_id"], schema=schema)
    op.create_table("project_skill_bindings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey(f"{schema}.workspace_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False), sa.Column("name", sa.String(80), nullable=False),
        sa.Column("skill_id", sa.String(36), sa.ForeignKey(f"{schema}.workspace_skills.id")),
        sa.Column("history", JSONB, nullable=False), sa.Column("pending_operation_id", sa.String(36)),
        sa.UniqueConstraint("project_id", "name", name="uq_project_skill_name"), schema=schema)
    op.create_index("ix_project_skill_bindings_project_id", "project_skill_bindings", ["project_id"], schema=schema)
    op.create_index("ix_project_skill_bindings_user_id", "project_skill_bindings", ["user_id"], schema=schema)
    op.create_table("skill_sync_operations",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False), sa.Column("name", sa.String(80), nullable=False),
        sa.Column("skill_id", sa.String(36), nullable=False), sa.Column("previous_skill_id", sa.String(36)),
        sa.Column("status", sa.String(32), nullable=False), sa.Column("error", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False), schema=schema)
    for column in ("user_id", "project_id"):
        op.create_index(f"ix_skill_sync_operations_{column}", "skill_sync_operations", [column], schema=schema)


def downgrade() -> None:
    for name in ("skill_sync_operations", "project_skill_bindings", "workspace_skills"):
        op.drop_table(name, schema=settings.postgres_schema)
