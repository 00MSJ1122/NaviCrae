from alembic import context
from commerce_hub.infrastructure.mysql import Base, Database
from commerce_hub.bootstrap.settings import Settings
config=context.config
connection=config.attributes.get("connection")
def run(conn):
    context.configure(connection=conn,target_metadata=Base.metadata,compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
if connection is not None:
    run(connection)
else:
    with Database(Settings()).engine.connect() as conn:
        run(conn)
