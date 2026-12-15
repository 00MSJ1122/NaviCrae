"""LangGraph checkpoints and writes in the existing MySQL boundary."""
from alembic import op
from commerce_hub.infrastructure.mysql import GraphCheckpoint, GraphWrite
revision="0002"
down_revision="0001"
branch_labels=None
depends_on=None

def upgrade():
    GraphCheckpoint.__table__.create(op.get_bind())
    GraphWrite.__table__.create(op.get_bind())

def downgrade():
    GraphWrite.__table__.drop(op.get_bind())
    GraphCheckpoint.__table__.drop(op.get_bind())
