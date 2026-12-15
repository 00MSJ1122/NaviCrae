"""Persist the workspace refresh schedule, lease and completed snapshot revision."""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    from commerce_hub.infrastructure.mysql import WorkspaceRefresh
    WorkspaceRefresh.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    from commerce_hub.infrastructure.mysql import WorkspaceRefresh
    WorkspaceRefresh.__table__.drop(op.get_bind(), checkfirst=True)
