from alembic import op
import sqlalchemy as sa
from commerce_hub.infrastructure.mysql import ReplenishmentProposal,ReplenishmentExecution
revision="0003"
down_revision="0002"
branch_labels=None
depends_on=None

def upgrade():
    op.add_column("actor",sa.Column("roles",sa.JSON(),nullable=True))
    op.execute(sa.text("UPDATE actor SET roles = JSON_ARRAY('ANALYST', 'EXECUTOR')"))
    op.alter_column("actor","roles",existing_type=sa.JSON(),nullable=False)
    ReplenishmentProposal.__table__.create(op.get_bind())
    ReplenishmentExecution.__table__.create(op.get_bind())

def downgrade():
    ReplenishmentExecution.__table__.drop(op.get_bind())
    ReplenishmentProposal.__table__.drop(op.get_bind())
    op.drop_column("actor","roles")
