"""Persistent immutable draft revisions and formal resource manifests."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from app.config import settings
from app.models.workspace import WorkspaceDraft, WorkspaceDraftRevision, WorkspaceImport
revision = '0012_phase23_drafts'
down_revision = '0011_phase22_chat'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    schema = settings.postgres_schema
    columns = {c['name'] for c in sa.inspect(bind).get_columns('workspace_versions', schema=schema)}
    if 'assets' not in columns:
        op.add_column('workspace_versions', sa.Column('assets', JSONB(), nullable=False, server_default='{}'), schema=schema)
    if 'main_file' not in columns:
        op.add_column('workspace_versions', sa.Column('main_file', sa.String(300), nullable=True), schema=schema)
    for model in (WorkspaceDraft, WorkspaceDraftRevision, WorkspaceImport):
        model.__table__.create(bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for model in (WorkspaceImport, WorkspaceDraftRevision, WorkspaceDraft):
        model.__table__.drop(bind, checkfirst=True)
    op.drop_column('workspace_versions', 'main_file', schema=settings.postgres_schema)
    op.drop_column('workspace_versions', 'assets', schema=settings.postgres_schema)
