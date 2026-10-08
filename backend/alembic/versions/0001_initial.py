"""Create the initial application schema.

Revision ID: 0001_v2_initial
Revises:
Create Date: 2026-09-21
"""

from alembic import op

from app.config import settings
from app.models.orm import Base


revision = "0001_v2_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create app and LangGraph schemas and all application tables."""
    op.execute(f'CREATE SCHEMA IF NOT EXISTS "{settings.postgres_schema}"')
    op.execute(f'CREATE SCHEMA IF NOT EXISTS "{settings.langgraph_schema}"')
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    op.execute(
        """
        INSERT INTO app.users (id, display_name)
        VALUES ('default_user', 'Default User')
        ON CONFLICT (id) DO NOTHING
        """
    )


def downgrade() -> None:
    """Drop all application tables while preserving the schemas."""
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)

