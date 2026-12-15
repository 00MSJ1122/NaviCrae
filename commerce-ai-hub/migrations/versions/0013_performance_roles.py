"""Widen the original role column before activating ADS_OPERATIONS."""
from alembic import op
import sqlalchemy as sa
revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("agent_task", "agent_id", existing_type=sa.String(8), type_=sa.String(32), existing_nullable=False)


def downgrade():
    # Keep the safe width: historical ADS_OPERATIONS roles must remain readable.
    pass
