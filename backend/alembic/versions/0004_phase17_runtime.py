"""Add async delivery, artifacts, and auth persistence.

Revision ID: 0004_phase17_runtime
Revises: 0003_event_tree
Create Date: 2026-10-08
"""

from alembic import op

from app.config import settings


revision = "0004_phase17_runtime"
down_revision = "0003_event_tree"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = settings.postgres_schema
    op.execute(
        f'ALTER TABLE "{schema}".users '
        "ADD COLUMN IF NOT EXISTS username VARCHAR(64)"
    )
    op.execute(
        f'ALTER TABLE "{schema}".users '
        "ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255)"
    )
    op.execute(
        f'ALTER TABLE "{schema}".users '
        "ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
    )
    op.execute(
        f"""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_users_username
        ON "{schema}".users (username)
        WHERE username IS NOT NULL
        """
    )
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS "{schema}".auth_sessions (
            id VARCHAR(36) NOT NULL,
            user_id VARCHAR(64) NOT NULL,
            token_hash VARCHAR(64) NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            revoked_at TIMESTAMPTZ,
            PRIMARY KEY (id),
            CONSTRAINT fk_auth_sessions_user
                FOREIGN KEY (user_id)
                REFERENCES "{schema}".users (id)
                ON DELETE CASCADE
        )
        """
    )
    op.execute(
        f'CREATE UNIQUE INDEX IF NOT EXISTS uq_auth_sessions_token_hash '
        f'ON "{schema}".auth_sessions (token_hash)'
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_auth_sessions_user_id '
        f'ON "{schema}".auth_sessions (user_id)'
    )

    op.execute(
        f'ALTER TABLE "{schema}".runs '
        "ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'async'"
    )
    op.execute(
        f'ALTER TABLE "{schema}".runs '
        "ADD COLUMN IF NOT EXISTS delivery_status VARCHAR(32) "
        "NOT NULL DEFAULT 'pending'"
    )
    op.execute(
        f'ALTER TABLE "{schema}".runs '
        "ADD COLUMN IF NOT EXISTS artifact_id VARCHAR(36)"
    )
    op.execute(
        f'ALTER TABLE "{schema}".runs '
        "ADD COLUMN IF NOT EXISTS parent_run_id VARCHAR(36)"
    )
    op.execute(
        f'ALTER TABLE "{schema}".runs '
        "ADD COLUMN IF NOT EXISTS done_at TIMESTAMPTZ"
    )
    op.execute(
        f'ALTER TABLE "{schema}".runs '
        "ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ"
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_runs_kind ON "{schema}".runs (kind)'
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_runs_delivery_status '
        f'ON "{schema}".runs (delivery_status)'
    )
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'fk_runs_parent_run'
                  AND conrelid = '{schema}.runs'::regclass
            ) THEN
                ALTER TABLE "{schema}".runs
                ADD CONSTRAINT fk_runs_parent_run
                FOREIGN KEY (parent_run_id)
                REFERENCES "{schema}".runs (id)
                ON DELETE SET NULL;
            END IF;
        END
        $$;
        """
    )

    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS "{schema}".artifacts (
            id VARCHAR(36) NOT NULL,
            thread_id VARCHAR(36) NOT NULL,
            run_id VARCHAR(36) NOT NULL,
            user_id VARCHAR(64) NOT NULL,
            kind VARCHAR(40) NOT NULL DEFAULT 'report',
            path TEXT NOT NULL,
            mime_type VARCHAR(160) NOT NULL DEFAULT 'application/json',
            size_bytes BIGINT NOT NULL DEFAULT 0,
            expires_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (id),
            CONSTRAINT fk_artifacts_thread
                FOREIGN KEY (thread_id)
                REFERENCES "{schema}".threads (id)
                ON DELETE CASCADE,
            CONSTRAINT fk_artifacts_run
                FOREIGN KEY (run_id)
                REFERENCES "{schema}".runs (id)
                ON DELETE CASCADE,
            CONSTRAINT fk_artifacts_user
                FOREIGN KEY (user_id)
                REFERENCES "{schema}".users (id)
                ON DELETE CASCADE
        )
        """
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_artifacts_thread_id '
        f'ON "{schema}".artifacts (thread_id)'
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_artifacts_run_id '
        f'ON "{schema}".artifacts (run_id)'
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_artifacts_user_id '
        f'ON "{schema}".artifacts (user_id)'
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_artifacts_thread_created '
        f'ON "{schema}".artifacts (thread_id, created_at)'
    )
    op.execute(
        f'CREATE INDEX IF NOT EXISTS ix_artifacts_expires '
        f'ON "{schema}".artifacts (expires_at)'
    )


def downgrade() -> None:
    schema = settings.postgres_schema
    op.execute(f'DROP TABLE IF EXISTS "{schema}".artifacts')
    op.execute(
        f'ALTER TABLE "{schema}".runs DROP CONSTRAINT IF EXISTS fk_runs_parent_run'
    )
    op.execute(f'DROP INDEX IF EXISTS "{schema}".ix_runs_delivery_status')
    op.execute(f'DROP INDEX IF EXISTS "{schema}".ix_runs_kind')
    for column in (
        "delivered_at",
        "done_at",
        "parent_run_id",
        "artifact_id",
        "delivery_status",
        "kind",
    ):
        op.execute(
            f'ALTER TABLE "{schema}".runs DROP COLUMN IF EXISTS {column}'
        )
    op.execute(f'DROP TABLE IF EXISTS "{schema}".auth_sessions')
    op.execute(f'DROP INDEX IF EXISTS "{schema}".uq_users_username')
    for column in ("updated_at", "password_hash", "username"):
        op.execute(
            f'ALTER TABLE "{schema}".users DROP COLUMN IF EXISTS {column}'
        )
