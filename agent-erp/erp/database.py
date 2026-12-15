import json
import os
from datetime import datetime, timezone
from contextlib import contextmanager
from decimal import Decimal
from sqlalchemy import (Column, Integer, LargeBinary, MetaData, Numeric, String, Table, Text,
                        UniqueConstraint, create_engine, event, inspect)
from sqlalchemy.dialects.mysql import LONGTEXT
from .catalog import ROOT, CATALOG, JSON_FIELDS


def environment():
    result = {}
    p = ROOT / '.env'
    if p.exists():
        for line in p.read_text('utf8').splitlines():
            if '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                result[k] = v
    result.update({k: v for k, v in os.environ.items() if k.startswith('ERP_')})
    return result


class Database:
    def __init__(self, url=None):
        cfg = environment()
        self.url = url or cfg.get('ERP_DATABASE_URL')
        if not self.url:
            raise RuntimeError('ERP_DATABASE_URL_REQUIRED')
        self.engine = create_engine(self.url, pool_pre_ping=True)
        if self.engine.dialect.name == 'sqlite':
            @event.listens_for(self.engine, 'connect')
            def foreign_keys(conn, _):
                conn.execute('PRAGMA foreign_keys=ON')
        elif self.engine.url.host not in {'127.0.0.1', 'localhost'} or self.engine.url.database != 'agent_erp':
            raise RuntimeError('INDEPENDENT_ERP_DATABASE_REQUIRED')
        self.meta = MetaData()
        structured_text = Text().with_variant(LONGTEXT(), 'mysql')
        self.tables = {}
        for name, fields in CATALOG.items():
            cols = []
            primary = [f for f in fields if f['pk']]
            for f in fields:
                pk = bool(f['pk'])
                kind = f['type']
                key_length = min(191, 700 // max(1, len(primary)))
                typ = Integer if kind == 'INTEGER' else Numeric(28, 8) if kind in {'REAL', 'NUMERIC'} else LargeBinary if kind == 'BLOB' else String(key_length) if pk else structured_text if f['name'] in JSON_FIELDS else Text
                kwargs = {'primary_key': pk, 'nullable': not pk}
                if pk and len(primary) == 1 and kind == 'INTEGER':
                    kwargs['autoincrement'] = True
                cols.append(Column(f['name'], typ, **kwargs))
            if not primary:
                cols.insert(0, Column('_local_id', Integer, primary_key=True, autoincrement=True))
            self.tables[name] = Table(name, self.meta, *cols, mysql_row_format='DYNAMIC')
        self.records = Table('local_record_meta', self.meta,
            Column('resource', String(100), primary_key=True), Column('record_key', String(191), primary_key=True),
            Column('revision', Integer, nullable=False), Column('data', structured_text, nullable=False))
        self.accounts = Table('local_accounts', self.meta,
            Column('id', Integer, primary_key=True, autoincrement=True), Column('username', String(100), unique=True),
            Column('password_hash', Text, nullable=False), Column('data', Text, nullable=False))
        self.roles = Table('local_roles', self.meta, Column('id', Integer, primary_key=True, autoincrement=True),
            Column('name', String(100), unique=True), Column('data', Text, nullable=False))
        self.sessions = Table('local_sessions', self.meta, Column('token_hash', String(64), primary_key=True),
            Column('account_id', Integer, nullable=False), Column('expires_at', String(40), nullable=False),
            Column('kind', String(16), nullable=False))
        self.keys = Table('local_idempotency', self.meta, Column('key_hash', String(64), primary_key=True),
            Column('request_hash', String(64), nullable=False), Column('response', structured_text, nullable=False))
        self.coverage = Table('local_coverage', self.meta, Column('id', Integer, primary_key=True, autoincrement=True),
            Column('data', Text, nullable=False))
        self.exports = Table('local_export', self.meta, Column('id', String(64), primary_key=True),
            Column('data', structured_text, nullable=False), Column('created_at', String(40), nullable=False))
        self.guard = Table('local_write_guard', self.meta, Column('id', Integer, primary_key=True))
        self.meta.create_all(self.engine)
        # Additive nullable fields preserve existing records on upgraded installations.
        inspector = inspect(self.engine)
        with self.engine.begin() as migration:
            for table in self.tables.values():
                existing = {col["name"] for col in inspector.get_columns(table.name)}
                for column in table.c:
                    if column.name not in existing:
                        typ = column.type.compile(dialect=self.engine.dialect)
                        migration.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {typ} NULL'
                            if self.engine.dialect.name == "sqlite" else
                            f"ALTER TABLE {table.name} ADD COLUMN {column.name} {typ} NULL")
        if self.engine.dialect.name == 'mysql':
            # Large warehouse counts retain their entire frozen snapshot and audit payload.
            inspector = inspect(self.engine)
            targets = {name: {col.name for col in table.c if col.name in JSON_FIELDS and isinstance(col.type, Text)}
                       for name, table in self.tables.items()}
            targets.update(local_record_meta={'data'}, local_export={'data'}, local_idempotency={'response'})
            with self.engine.begin() as migration:
                for table, columns in targets.items():
                    if not columns:
                        continue
                    existing = {col['name']: col for col in inspector.get_columns(table)}
                    for column in columns:
                        spec = existing[column]
                        if not isinstance(spec['type'], LONGTEXT):
                            nullable = 'NULL' if spec['nullable'] else 'NOT NULL'
                            migration.exec_driver_sql(f'ALTER TABLE `{table}` MODIFY COLUMN `{column}` LONGTEXT {nullable}')
        with self.engine.begin() as c:
            if c.execute(self.guard.select()).first() is None:
                c.execute(self.guard.insert().values(id=1))
            migrations = self.tables['schema_migrations']
            if not c.execute(migrations.select().where(migrations.c.version == 1)).first():
                c.execute(migrations.insert().values(version=1, name='independent-erp-initial-structure',
                    applied_at=datetime.now(timezone.utc).isoformat()))
            if not c.execute(migrations.select().where(migrations.c.version == 2)).first():
                c.execute(migrations.insert().values(version=2, name='large-business-document-payloads',
                    applied_at=datetime.now(timezone.utc).isoformat()))

            if not c.execute(migrations.select().where(migrations.c.version == 3)).first():
                c.execute(migrations.insert().values(version=3, name='workspace-business-fields-and-evidence',
                    applied_at=datetime.now(timezone.utc).isoformat()))

    @contextmanager
    def transaction(self):
        with self.engine.begin() as conn:
            # One database transaction owns all workflow effects and the idempotency receipt.
            if self.engine.dialect.name == 'sqlite':
                conn.exec_driver_sql('BEGIN IMMEDIATE')
            yield conn

    def lock(self, conn):
        conn.execute(self.guard.select().where(self.guard.c.id == 1).with_for_update()).first()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, default=str, separators=(',', ':'))


def pack(value):
    return dumps(value) if isinstance(value, (dict, list)) else value


def unpack(row):
    data = dict(row)
    for k, v in list(data.items()):
        if isinstance(v, Decimal):
            data[k] = int(v) if v == v.to_integral_value() else float(v)
        if k in JSON_FIELDS and isinstance(v, str):
            try:
                data[k] = json.loads(v)
            except ValueError:
                pass
    return data
