"""Keep existing compilation deliverables beyond the transient artifact TTL."""
from alembic import op
from app.models.orm import APP_SCHEMA

revision = "0015_persistent_compile"
down_revision = "0014_phase24_subtasks"
branch_labels = None
depends_on = None


def upgrade():
    # Only retained files can be preserved; expired files already removed cannot
    # be recreated. No Run, checkpoint, candidate or formal text is rewritten.
    op.execute(f"""UPDATE {APP_SCHEMA}.artifacts AS a SET expires_at = NULL
        WHERE a.kind IN ('workspace_pdf', 'compile_log', 'compile_source')
        OR (a.kind = 'workspace' AND a.path LIKE '%latex-project.zip'
            AND EXISTS (SELECT 1 FROM {APP_SCHEMA}.artifacts AS pdf
                WHERE pdf.run_id = a.run_id AND pdf.kind IN ('workspace_pdf', 'compile_log')))""")


def downgrade():
    # Retention is intentionally not shortened during rollback.
    pass
