import asyncio
import copy
import json

from sqlalchemy import func, select

from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.mysql import Actor, AnalysisRun, FactRecord
from commerce_hub.modules.integrations.operations import publish_operations
from tests.integration.test_api_reports import client_for
from tests.integration.test_operations_runtime import publish_demo


def body(store="SA", scenario="SUPPLY_OPERATIONS", question="核查当前业务记录中需要处理的问题"):
    return {"storeId": store, "scenario": scenario, "question": question}


def restore(client, value=None, key="restore"):
    return client.post("/api/v1/operations/snapshots", json=value or body(),
                       headers={"Idempotency-Key": key})


def complete(c):
    while asyncio.run(c.executor.execute()):
        pass


def test_snapshot_reuses_pending_and_completed_analysis_and_handling_after_restart(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    client = client_for(c)
    first = restore(client)
    assert first.status_code == 202, first.text
    aid = first.json()["analysisId"]
    pending = restore(client, key="return-while-running")
    assert pending.status_code == 200 and pending.json()["analysisId"] == aid
    assert pending.json()["snapshotReused"] is True
    complete(c)
    record = client.get(f"/api/v1/operations/analyses/{aid}/records").json()["items"][0]
    handling = client.post(f"/api/v1/operations/analyses/{aid}/records/{record['recordKey']}/handling",
                          json={"revision": 0, "state": "IN_PROGRESS", "note": "已安排责任人核对"},
                          headers={"Idempotency-Key": "saved-handling"})
    assert handling.status_code == 200
    restarted = Container(seeded.settings, seeded.db, seeded.store)
    returned = restore(client_for(restarted), key="return-after-restart")
    assert returned.status_code == 200 and returned.json()["analysisId"] == aid
    records = client.get(f"/api/v1/operations/analyses/{aid}/records?pageSize=2").json()
    assert len(records["items"]) == 2 and records["pagination"]["totalRows"] > 2
    assert records["items"][0]["processing"]["state"] == "IN_PROGRESS"
    with c.db.uow() as session:
        assert session.scalar(select(func.count()).select_from(AnalysisRun)) == 1


def test_snapshots_are_separate_for_store_scenario_question_and_current_source(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    with c.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.store_ids = ["SA", "SB"]
        actor.auth_epoch += 1
    scope = c.auth.resolve_scope(c.auth.login("support-a", "synthetic-test-password").token)
    bundle = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    publish_operations(c, scope, bundle)
    other = copy.deepcopy(bundle)
    other["storeId"] = "SB"
    publish_operations(c, scope, other)
    client = client_for(c)
    values = [body(), body(store="SB"), body(scenario="SERVICE_OPERATIONS"), body(question="核查在途单据")]
    ids = [restore(client, value, f"scope-{i}").json()["analysisId"] for i, value in enumerate(values)]
    assert len(set(ids)) == 4
    for i, value in enumerate(values):
        assert restore(client, value, f"reopen-{i}").json()["analysisId"] == ids[i]
    newer = copy.deepcopy(bundle)
    newer["capturedAt"] = newer["dataAsOf"] = "2026-11-13T00:00:00+08:00"
    publish_operations(c, scope, newer)
    updated = restore(client, key="new-source")
    assert updated.status_code == 202 and updated.json()["analysisId"] not in ids
    assert restore(client, body(store="SB"), "unchanged-store").json()["analysisId"] == ids[1]


def test_snapshot_respects_current_scope_revocation_and_does_not_return_failed_results(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    client = client_for(c)
    aid = restore(client).json()["analysisId"]
    assert restore(client_for(c, "support-b")).status_code == 403
    with c.db.uow() as session:
        session.get(AnalysisRun, aid).state = "FAILED"
    retry = restore(client, key="retry-failed")
    assert retry.status_code == 202 and retry.json()["analysisId"] != aid
    with c.db.uow() as session:
        source = session.scalar(select(FactRecord).where(FactRecord.source_id == "operations:SA"))
        source.revoked = True
    denied = restore(client, key="revoked")
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "SOURCE_REVOKED"


def test_snapshot_uses_completed_result_while_same_source_is_being_rechecked(seeded):
    from commerce_hub.entrypoints.api.routers.operations import AnalysisBody, request_for_operations

    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    client = client_for(c)
    completed_id = restore(client).json()["analysisId"]
    complete(c)
    request = request_for_operations(c, seeded.scope, AnalysisBody(**body()))
    newer_id = c.analyses.create(seeded.scope, request, "background-recheck")["analysisId"]
    assert newer_id != completed_id
    restored = restore(client, key="reopen-during-recheck").json()
    assert restored["analysisId"] == completed_id
    assert restored["state"] in {"SUCCEEDED", "DEGRADED", "BLOCKED"}
    assert client.get(f"/api/v1/operations/analyses/{completed_id}/records").status_code == 200


def test_live_snapshot_captures_only_missing_store_and_never_refreshes_saved_sources(seeded, monkeypatch):
    from commerce_hub.entrypoints.api.routers import operations
    from commerce_hub.foundation.errors import HubError

    c = Container(seeded.settings.model_copy(update={"operations_source_mode": "erp-readonly"}),
                  seeded.db, seeded.store)
    calls, available = [], set()

    def latest(container, scope, sid):
        if sid not in available:
            raise HubError("OPERATIONS_CAPTURE_REQUIRED", 409)
        return {"storeId": sid, "saved": True}

    async def capture(container, scope, sid, start, end):
        calls.append((sid, start, end))
        available.add(sid)

    monkeypatch.setattr(operations, "latest", latest)
    monkeypatch.setattr(operations, "request_for_operations", lambda *args: {"saved": True})
    monkeypatch.setattr(operations, "saved_analysis", lambda *args: {
        "analysisId": "saved", "state": "SUCCEEDED", "snapshotReused": True,
    })
    monkeypatch.setattr(
        "commerce_hub.modules.integrations.adapters.teaching_erp.operations.capture_operations", capture)
    client = client_for(c)
    assert restore(client).status_code == 200
    assert len(calls) == 1 and calls[0][0] == "SA"
    for i in range(3):
        assert restore(client, key=f"saved-{i}").json()["analysisId"] == "saved"
    assert len(calls) == 1
    assert restore(client, body(store="SX"), "denied").status_code == 403
    assert len(calls) == 1
