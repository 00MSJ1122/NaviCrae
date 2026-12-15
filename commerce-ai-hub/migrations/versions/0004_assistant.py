"""Independent assistant request/classification ledger."""
from alembic import op
from commerce_hub.infrastructure.assistant_models import AssistantRequestRecord, AssistantModelCallRecord

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    AssistantRequestRecord.__table__.create(op.get_bind())
    AssistantModelCallRecord.__table__.create(op.get_bind())


def downgrade():
    AssistantModelCallRecord.__table__.drop(op.get_bind())
    AssistantRequestRecord.__table__.drop(op.get_bind())
