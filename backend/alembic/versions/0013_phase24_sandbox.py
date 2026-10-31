"""User unique persistent sandbox bindings."""
from alembic import op
from app.models.sandbox import UserSandbox
revision = "0013_phase24_sandbox"
down_revision = "0012_phase23_drafts"
branch_labels = None
depends_on = None


def upgrade():
    UserSandbox.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    UserSandbox.__table__.drop(op.get_bind(), checkfirst=True)
