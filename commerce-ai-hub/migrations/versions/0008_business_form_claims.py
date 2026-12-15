"""Prevent a second platform document from submitting the same business evidence."""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    from commerce_hub.infrastructure.business_form_models import BusinessFormClaim
    BusinessFormClaim.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    from commerce_hub.infrastructure.business_form_models import BusinessFormClaim
    BusinessFormClaim.__table__.drop(op.get_bind(), checkfirst=True)
