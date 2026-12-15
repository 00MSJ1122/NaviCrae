"""Grant the configured local platform admin its explicit workspace role."""

from alembic import op
from sqlalchemy import select, update

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    from commerce_hub.foundation.clock import new_id
    from commerce_hub.infrastructure.mysql import Actor, AuditEvent

    connection = op.get_bind()
    actors = Actor.__table__
    actor = connection.execute(select(actors).where(
        actors.c.id == "DEMO_A", actors.c.username == "admin").with_for_update()).mappings().first()
    if actor and "ADMIN" not in actor["roles"]:
        connection.execute(update(actors).where(actors.c.id == actor["id"]).values(
            roles=[*actor["roles"], "ADMIN"]))
        connection.execute(AuditEvent.__table__.insert().values(id=new_id(), actor_id=actor["id"],
            event_type="WORKSPACE_ADMIN_GRANTED", reason_code="CONFIGURED_PLATFORM_ADMIN",
            details_json={"tenantId": actor["tenant_id"], "environment": actor["environment"]}))


def downgrade():
    # An explicit administrator grant is durable account configuration.
    pass
