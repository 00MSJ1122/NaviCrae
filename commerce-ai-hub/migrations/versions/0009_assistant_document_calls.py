"""Separate durable ledger for evidence-grounded company answers."""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    from commerce_hub.infrastructure.assistant_models import AssistantDocumentCallRecord
    AssistantDocumentCallRecord.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    from commerce_hub.infrastructure.assistant_models import AssistantDocumentCallRecord
    AssistantDocumentCallRecord.__table__.drop(op.get_bind(), checkfirst=True)
