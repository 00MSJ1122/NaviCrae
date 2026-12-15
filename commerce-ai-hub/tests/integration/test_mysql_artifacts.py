import hashlib
import pytest
from sqlalchemy import inspect
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database, Actor
from commerce_hub.infrastructure.artifacts import ArtifactStore


@pytest.fixture(scope="module")
def db():
    d = Database(Settings())
    d.migrate()
    return d


def test_mysql_migration_repeatable(db):
    db.migrate()
    names = set(inspect(db.engine).get_table_names()) - {"alembic_version"}
    assert names == {
        "actor",
        "auth_session",
        "fact_record",
        "knowledge_document",
        "analysis_snapshot",
        "analysis_run",
        "agent_task",
        "evidence_item",
        "audit_event",
        "graph_checkpoint",
        "graph_write",
        "replenishment_proposal",
        "replenishment_execution",
        "assistant_requests",
        "assistant_model_calls",
        "internal_document_versions",
        "internal_document_sections",
        "company_knowledge_chunks",
        "company_knowledge_generations",
        "company_knowledge_members",
        "company_knowledge_active",
    }
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT VERSION()").scalar().startswith("8.4.")


def test_transaction_rollback(db):
    with pytest.raises(RuntimeError):
        with db.uow() as s:
            s.add(
                Actor(
                    id="ROLLBACK",
                    username="rollback",
                    password_hash="not-a-password",
                    tenant_id="T",
                    environment="sandbox",
                    store_ids=[],
                    auth_epoch=1,
                    enabled=True,
                )
            )
            s.flush()
            raise RuntimeError("abort")
    with db.uow() as s:
        assert s.get(Actor, "ROLLBACK") is None


def test_private_artifacts_are_immutable_and_verified(tmp_path):
    store = ArtifactStore(tmp_path)
    ref = store.put_immutable(b"original")
    assert ref.content_hash == hashlib.sha256(b"original").hexdigest()
    assert store.read(ref) == b"original"
    again = store.put_immutable(b"original")
    assert again == ref
    store.put_named("ai/T/A/C/P/response.json", b"response")
    with pytest.raises(ValueError, match="IMMUTABLE"):
        store.put_named("ai/T/A/C/P/response.json", b"other")
    with pytest.raises(ValueError):
        store.put_named("../escape", b"bad")
    (tmp_path / ref.path).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="HASH"):
        store.read(ref)


def test_windows_extended_path_resolution_keeps_private_root(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    if os.name != 'nt':
        pytest.skip('Windows extended path equivalence')
    store = ArtifactStore(tmp_path)
    original = Path.resolve
    def extended(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if 'objects' in path.parts and not str(result).startswith('\\\\?\\'):
            return Path('\\\\?\\' + str(result))
        return result
    monkeypatch.setattr(Path, 'resolve', extended)
    ref = store.put_immutable(b'concurrent-private-source')
    assert store.read(ref) == b'concurrent-private-source'
    with pytest.raises(ValueError, match='ARTIFACT_PATH_DENIED'):
        store.put_named('../outside', b'blocked')


def test_gc_dry_run_preserves_referenced_and_recent_artifacts(tmp_path):
    import os
    import time

    store = ArtifactStore(tmp_path)
    kept = store.put_immutable(b"kept")
    old = store.put_immutable(b"orphan")
    recent = store.put_immutable(b"recent")
    os.utime(tmp_path / old.path, (time.time() - 7200, time.time() - 7200))
    assert store.collect_orphans({kept.path}, minimum_age=3600) == [old.path]
    assert (tmp_path / old.path).exists()
    assert store.collect_orphans({kept.path}, minimum_age=3600, delete=True) == [old.path]
    assert not (tmp_path / old.path).exists()
    assert store.read(recent) == b"recent"
    assert store.read(kept) == b"kept"
