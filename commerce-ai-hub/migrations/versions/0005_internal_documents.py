"""Internal approved document versions and ACL sections."""
from alembic import op
from commerce_hub.infrastructure.document_models import DocumentVersion, DocumentSection
revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    DocumentVersion.__table__.create(op.get_bind())
    DocumentSection.__table__.create(op.get_bind())


def downgrade():
    DocumentSection.__table__.drop(op.get_bind())
    DocumentVersion.__table__.drop(op.get_bind())
