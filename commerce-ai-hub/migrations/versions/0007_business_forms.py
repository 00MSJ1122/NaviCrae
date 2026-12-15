"""Warehouse and logistics platform drafts and separate ERP execution."""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    from commerce_hub.infrastructure.business_form_models import (
        BusinessForm, BusinessFormEvent, BusinessFormExecution,
    )
    for model in (BusinessForm, BusinessFormEvent, BusinessFormExecution):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    from commerce_hub.infrastructure.business_form_models import (
        BusinessForm, BusinessFormEvent, BusinessFormExecution,
    )
    for model in (BusinessFormExecution, BusinessFormEvent, BusinessForm):
        model.__table__.drop(op.get_bind(), checkfirst=True)

