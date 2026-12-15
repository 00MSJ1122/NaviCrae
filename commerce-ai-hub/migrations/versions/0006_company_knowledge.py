"""Company document review status, filename provenance and hybrid index catalog."""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    # 0005 imports current mapped tables; a fresh upgrade may already have these columns.
    columns = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('internal_document_versions')}
    if 'review_status' not in columns:
        op.add_column('internal_document_versions', sa.Column('review_status', sa.String(16), nullable=False, server_default='APPROVED'))
    if 'source_filename' not in columns:
        op.add_column('internal_document_versions', sa.Column('source_filename', sa.String(255), nullable=True))
    from commerce_hub.infrastructure.knowledge_models import (
        KnowledgeChunk, KnowledgeGeneration, KnowledgeMember, KnowledgeActiveIndex,
    )
    for table in (KnowledgeChunk, KnowledgeGeneration, KnowledgeMember, KnowledgeActiveIndex):
        table.__table__.create(op.get_bind())


def downgrade():
    from commerce_hub.infrastructure.knowledge_models import (
        KnowledgeChunk, KnowledgeGeneration, KnowledgeMember, KnowledgeActiveIndex,
    )
    for table in (KnowledgeActiveIndex, KnowledgeMember, KnowledgeGeneration, KnowledgeChunk):
        table.__table__.drop(op.get_bind(), checkfirst=True)
    op.drop_column('internal_document_versions', 'source_filename')
    op.drop_column('internal_document_versions', 'review_status')
