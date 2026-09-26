"""Add event tree metadata.

Revision ID: 0003_event_tree
Revises: 0002_chunks
Create Date: 2026-09-26
"""

from alembic import op

from app.config import settings


revision = "0003_event_tree"
down_revision = "0002_chunks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = settings.postgres_schema
    op.execute(
        f'ALTER TABLE "{schema}".events '
        "ADD COLUMN IF NOT EXISTS event_key VARCHAR(200)"
    )
    op.execute(
        f'ALTER TABLE "{schema}".events '
        "ADD COLUMN IF NOT EXISTS parent_id VARCHAR(220)"
    )
    op.execute(
        f'ALTER TABLE "{schema}".events '
        "ADD COLUMN IF NOT EXISTS status VARCHAR(40)"
    )


def downgrade() -> None:
    schema = settings.postgres_schema
    op.execute(f'ALTER TABLE "{schema}".events DROP COLUMN IF EXISTS status')
    op.execute(f'ALTER TABLE "{schema}".events DROP COLUMN IF EXISTS parent_id')
    op.execute(f'ALTER TABLE "{schema}".events DROP COLUMN IF EXISTS event_key')

