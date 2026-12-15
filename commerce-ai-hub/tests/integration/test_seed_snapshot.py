import copy
import json
import pytest
from sqlalchemy import select, func
from commerce_hub.bootstrap.settings import ROOT, Settings
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import AuthService
from commerce_hub.infrastructure.mysql import KnowledgeDocument, FactRecord, AnalysisSnapshot
from commerce_hub.infrastructure.artifacts import ArtifactStore
from commerce_hub.modules.integrations.seed import SeedImporter
from commerce_hub.modules.integrations.snapshots import SnapshotService


def seed_parts(clean_db, tmp_path):
    settings = Settings(
        artifact_root=tmp_path,
        demo_password_a="synthetic-test-password",
        demo_password_b="synthetic-test-password",
        demo_password_approver="synthetic-approver-password",
    )
    store = ArtifactStore(tmp_path)
    seed = json.loads((ROOT / "fixtures/demo/seed.json").read_text(encoding="utf-8"))
    importer = SeedImporter(clean_db, store, settings)
    return settings, store, seed, importer


def test_seed_twice_is_noop_and_same_version_edit_rejected(clean_db, tmp_path):
    settings, store, seed, importer = seed_parts(clean_db, tmp_path)
    importer.run(seed)
    importer.run(seed)
    with clean_db.uow() as s:
        assert s.scalar(select(func.count()).select_from(KnowledgeDocument)) == 7
        assert s.scalar(select(func.count()).select_from(FactRecord)) == 4
    changed = copy.deepcopy(seed)
    doc = changed["documents"][0]
    doc["approvedBy"] = "OTHER_CURATOR"
    meta = {k: v for k, v in doc.items() if k not in ("chunks", "contentHash", "metadataHash", "revoked")}
    doc["metadataHash"] = digest(meta)
    with pytest.raises(HubError, match="VERSION_IMMUTABLE"):
        importer.run(changed)


def test_missing_delivery_snapshot_reusable_but_revocation_current(clean_db, tmp_path):
    settings, store, seed, importer = seed_parts(clean_db, tmp_path)
    importer.run(seed)
    auth = AuthService(clean_db)
    scope = auth.resolve_scope(auth.login("support-a", "synthetic-test-password").token)
    cases = json.loads((ROOT / "evals/mvp_cases.json").read_text(encoding="utf-8"))["cases"]
    req = next(x["request"] for x in cases if x["caseId"] == "D06")
    service = SnapshotService(clean_db, store, settings)
    one = service.freeze(req, scope, settings.release_id)
    two = service.freeze(req, scope, settings.release_id)
    assert one == two
    manifest = service.read(one, scope.to_wire())
    fact = service.read_fact(manifest["facts"][0], scope.to_wire())
    assert fact["deliveredAt"] is None
    assert manifest["request"]["asOf"] == "2026-11-12T00:00:00Z"
    with clean_db.uow() as s:
        s.get(FactRecord, manifest["facts"][0]["id"]).revoked = True
    with pytest.raises(HubError) as e:
        service.read_fact(manifest["facts"][0], scope.to_wire())
    assert e.value.status == 403


def test_other_store_denied_before_body_and_no_snapshot(clean_db, tmp_path):
    settings, store, seed, importer = seed_parts(clean_db, tmp_path)
    importer.run(seed)
    auth = AuthService(clean_db)
    scope = auth.resolve_scope(auth.login("support-a", "synthetic-test-password").token)
    req = json.loads((ROOT / "evals/mvp_cases.json").read_text(encoding="utf-8"))["cases"][-1]["request"]
    service = SnapshotService(clean_db, store, settings)
    with pytest.raises(HubError) as e:
        service.freeze(req, scope, settings.release_id)
    assert e.value.status == 403
    with clean_db.uow() as s:
        assert s.scalar(select(func.count()).select_from(AnalysisSnapshot)) == 0


def test_seed_unknown_target_rejected(clean_db, tmp_path):
    settings, store, seed, importer = seed_parts(clean_db, tmp_path)
    bad = settings.model_copy(update={"demo_database_name": "another_db"})
    with pytest.raises(HubError):
        SeedImporter(clean_db, store, bad).run(seed)


def test_configured_primary_demo_login_preserves_scope_and_uses_password_hash(clean_db, tmp_path):
    from pydantic import SecretStr
    from commerce_hub.foundation.identity import hash_password, verify_password
    from commerce_hub.infrastructure.mysql import Actor

    settings, store, seed, _ = seed_parts(clean_db, tmp_path)
    settings = settings.model_copy(update={
        "demo_username_a": "admin", "demo_password_a": SecretStr("admin"),
    })
    importer = SeedImporter(clean_db, store, settings)
    importer.run(seed)
    auth = AuthService(clean_db)
    login = auth.login("admin", "admin")
    assert auth.resolve_scope(login.token).actor_id == "DEMO_A"
    assert login.scope.store_ids == tuple(sorted(seed["actors"][0]["storeIds"]))
    importer.run(seed)
    with clean_db.uow() as s:
        actor = s.get(Actor, "DEMO_A")
        assert actor.username == "admin"
        assert actor.tenant_id == seed["actors"][0]["tenantId"]
        assert actor.roles == ["ANALYST", "EXECUTOR", "ADMIN"]
        assert actor.password_hash != "admin"
        assert verify_password("admin", actor.password_hash)
        assert s.get(Actor, "DEMO_B").username == "support-b"
        assert s.get(Actor, "DEMO_APPROVER").username == "support-approver"
    assert auth.resolve_scope(login.token).actor_id == "DEMO_A"
    for username, password in [("support-a", "admin"), ("admin", "wrong")]:
        with pytest.raises(HubError, match="INVALID_CREDENTIALS"):
            auth.login(username, password)
    with pytest.raises(ValueError, match="password length"):
        hash_password("admin")


def test_existing_configured_admin_receives_durable_role_without_invalidating_work(clean_db, tmp_path):
    from commerce_hub.infrastructure.mysql import Actor, AuditEvent
    from commerce_hub.foundation.identity import is_workspace_admin

    settings, store, seed, importer = seed_parts(clean_db, tmp_path)
    importer.run(seed)
    with clean_db.uow() as session:
        actor = session.get(Actor, "DEMO_A")
        actor.username = "admin"
        original_epoch, original_stores = actor.auth_epoch, list(actor.store_ids)
    admin_settings = settings.model_copy(update={"demo_username_a": "admin"})
    importer = SeedImporter(clean_db, store, admin_settings)
    importer.run(seed)
    importer.run(seed)
    with clean_db.uow() as session:
        actor = session.get(Actor, "DEMO_A")
        assert is_workspace_admin(actor)
        assert actor.auth_epoch == original_epoch and actor.store_ids == original_stores
        assert not is_workspace_admin(session.get(Actor, "DEMO_APPROVER"))
        assert session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "WORKSPACE_ADMIN_GRANTED")) == 1


def test_admin_data_migration_is_idempotent_and_preserves_other_accounts(actors, monkeypatch):
    import importlib.util
    from commerce_hub.infrastructure.mysql import Actor, AuditEvent

    module_spec = importlib.util.spec_from_file_location("admin_migration", ROOT / "migrations/versions/0011_workspace_admin.py")
    migration = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(migration)
    with actors.uow() as session:
        session.get(Actor, "DEMO_A").username = "admin"
    with actors.engine.begin() as connection:
        monkeypatch.setattr(migration.op, "get_bind", lambda: connection)
        migration.upgrade()
        migration.upgrade()
    with actors.uow() as session:
        actor = session.get(Actor, "DEMO_A")
        assert actor.roles == ["ANALYST", "EXECUTOR", "ADMIN"]
        assert actor.auth_epoch == 1 and actor.store_ids == ["SA"]
        assert session.get(Actor, "DEMO_B").roles == ["ANALYST", "EXECUTOR"]
        assert session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "WORKSPACE_ADMIN_GRANTED")) == 1
