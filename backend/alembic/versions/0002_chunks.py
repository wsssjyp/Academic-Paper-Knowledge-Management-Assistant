"""Add chunk-level evidence storage.

Revision ID: 0002_chunks
Revises: 0001_v2_initial
Create Date: 2026-09-26
"""

from alembic import op

from app.config import settings


revision = "0002_chunks"
down_revision = "0001_v2_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = settings.postgres_schema
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS "{schema}".chunks (
            chunk_id VARCHAR(220) NOT NULL,
            paper_id VARCHAR(160) NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            page_start INTEGER,
            page_end INTEGER,
            section VARCHAR(300) NOT NULL DEFAULT '',
            previous_chunk_id VARCHAR(220),
            next_chunk_id VARCHAR(220),
            metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (chunk_id),
            CONSTRAINT uq_chunks_paper_index UNIQUE (paper_id, chunk_index),
            CONSTRAINT fk_chunks_paper_id
                FOREIGN KEY (paper_id)
                REFERENCES "{schema}".papers (paper_id)
                ON DELETE CASCADE
        )
        """
    )
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS ix_chunks_paper_id
        ON "{schema}".chunks (paper_id)
        """
    )
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS ix_chunks_paper_created
        ON "{schema}".chunks (paper_id, created_at)
        """
    )


def downgrade() -> None:
    op.execute(f'DROP TABLE IF EXISTS "{settings.postgres_schema}".chunks')

