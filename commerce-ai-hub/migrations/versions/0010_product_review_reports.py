"""Add product-review reports and bounded model-call ledger."""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    from commerce_hub.infrastructure.product_review_models import ProductReviewReport, ProductReviewCall
    for model in (ProductReviewReport, ProductReviewCall):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    from commerce_hub.infrastructure.product_review_models import ProductReviewReport, ProductReviewCall
    for model in (ProductReviewCall, ProductReviewReport):
        model.__table__.drop(op.get_bind(), checkfirst=True)
