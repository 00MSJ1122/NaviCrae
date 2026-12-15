# ruff: noqa: E402
# Test-only DSN/mode must be loaded before importing application Settings.
import os
from pathlib import Path
from dotenv import dotenv_values

_test_config = dotenv_values(Path(__file__).parents[1] / ".env.tests")
if not _test_config.get("MYSQL_DSN"):
    raise RuntimeError("Independent .env.tests MYSQL_DSN required; application DB must not be reset")
os.environ["MYSQL_DSN"] = _test_config["MYSQL_DSN"]

os.environ["DEMO_USERNAME_A"] = "support-a"
os.environ["MVP_PROVIDER_MODE"] = "replay"
os.environ["BILLING_CURRENCY"] = "USD"
os.environ["OPERATIONS_SOURCE_MODE"] = "fixture"
os.environ["EMBEDDED_ANALYSIS_WORKER"] = "false"
os.environ["KNOWLEDGE_RETRIEVAL_MODE"] = "LEXICAL"
os.environ["REPLENISHMENT_SOURCE_MODE"] = "fixture"
os.environ["RP_ERP_WRITE_ENABLED"] = "false"
os.environ["BUSINESS_FORMS_ERP_WRITE_ENABLED"] = "false"
os.environ["ERP_CONNECTION_ID"] = "TEACHING_ERP"
os.environ["ERP_BASE_URL"] = "https://47.107.76.124/lingxing-erp"
os.environ["ERP_CA_FILE"] = str(Path(__file__).parents[1] / "assets/erp/observed-public-cert.pem")
os.environ["ALLOWED_ORIGIN"] = "http://127.0.0.1:8000"
import pytest
from sqlalchemy import delete
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database, Base, Actor
from commerce_hub.infrastructure import (  # noqa: F401
    assistant_models, business_form_models, document_models, knowledge_models, product_review_models,
)


@pytest.fixture(scope="session")
def database():
    settings = Settings()
    db = Database(settings)
    url = db.engine.url
    assert url.host == "127.0.0.1" and url.port == 13309 and url.database == "commerce_hub_agents", (
        "test reset requires this project's isolated local database"
    )
    db.migrate()
    yield db
    db.engine.dispose()


@pytest.fixture()
def clean_db(database):
    with database.uow() as s:
        for table in reversed(Base.metadata.sorted_tables):
            s.execute(delete(table))
    return database


@pytest.fixture()
def actors(clean_db):
    from commerce_hub.foundation.identity import hash_password

    with clean_db.uow() as s:
        for aid, name, stores in [("DEMO_A", "support-a", ["SA"]), ("DEMO_B", "support-b", ["SX"])]:
            s.add(
                Actor(
                    id=aid,
                    username=name,
                    password_hash=hash_password("synthetic-test-password"),
                    tenant_id="DEMO_TA",
                    environment="sandbox",
                    store_ids=stores,
                    auth_epoch=1,
                    enabled=True,
                )
            )
    return clean_db


@pytest.fixture()
def seeded(clean_db, tmp_path):
    import json
    from types import SimpleNamespace
    from commerce_hub.bootstrap.settings import ROOT
    from commerce_hub.foundation.identity import AuthService
    from commerce_hub.infrastructure.artifacts import ArtifactStore
    from commerce_hub.modules.integrations.seed import SeedImporter
    from commerce_hub.modules.integrations.snapshots import SnapshotService

    settings = Settings(
        artifact_root=tmp_path,
        demo_password_a="synthetic-test-password",
        demo_password_b="synthetic-test-password",
        demo_password_approver="synthetic-approver-password",
    )
    store = ArtifactStore(tmp_path)
    seed = json.loads((ROOT / "fixtures/demo/seed.json").read_text(encoding="utf-8"))
    SeedImporter(clean_db, store, settings).run(seed)
    auth = AuthService(clean_db)
    scope = auth.resolve_scope(auth.login("support-a", "synthetic-test-password").token)
    cases = json.loads((ROOT / "evals/mvp_cases.json").read_text(encoding="utf-8"))["cases"]
    return SimpleNamespace(
        db=clean_db,
        settings=settings,
        store=store,
        scope=scope,
        auth=auth,
        seed=seed,
        cases=cases,
        snapshots=SnapshotService(clean_db, store, settings),
    )


@pytest.fixture()
def analysis_pair(seeded):
    import json
    from commerce_hub.foundation.clock import new_id, digest
    from commerce_hub.infrastructure.mysql import AnalysisRun, AgentTask
    from commerce_hub.bootstrap.settings import ROOT

    x = seeded
    req = x.cases[0]["request"]
    ref = x.snapshots.freeze(req, x.scope, x.settings.release_id)
    aid, did, rid = new_id(), new_id(), new_id()
    runtime = json.loads((ROOT / "assets/contracts/initial-runtime.json").read_text(encoding="utf-8"))
    with x.db.uow() as s:
        s.add(
            AnalysisRun(
                id=aid,
                actor_id=x.scope.actor_id,
                tenant_id=x.scope.tenant_id,
                environment=x.scope.environment,
                scope_hash=x.scope.to_wire()["scopeHash"],
                auth_epoch=x.scope.auth_epoch,
                request_hash=digest(req),
                key_hash=digest(aid),
                snapshot_id=ref["snapshotId"],
                capability_release_id=x.settings.release_id,
                provider_mode=x.settings.provider_mode,
                state="PENDING",
                runtime_json=runtime,
            )
        )
        s.flush()
        s.add_all(
            [
                AgentTask(
                    id=did,
                    analysis_id=aid,
                    plan_version=1,
                    node_key="cx-domain",
                    agent_id="A09",
                    task_type="DOMAIN",
                    mode="DIRECT",
                    state="READY",
                ),
                AgentTask(
                    id=rid,
                    analysis_id=aid,
                    plan_version=1,
                    node_key="cx-review",
                    agent_id="A08",
                    task_type="REVIEW",
                    mode="DIRECT",
                    state="PENDING",
                ),
            ]
        )
    x.analysis_id, x.domain_id, x.review_id, x.snapshot_ref = aid, did, rid, ref
    return x
