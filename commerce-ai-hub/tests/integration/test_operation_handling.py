import asyncio
import copy
import json

import pytest
from sqlalchemy import select

from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.mysql import Actor, AuditEvent
from commerce_hub.modules.integrations.operations import publish_operations
from tests.integration.test_api_reports import client_for
from tests.integration.test_operations_runtime import publish_demo


@pytest.mark.parametrize("scenario", ["SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"])
def test_each_record_can_save_handling_with_source_auth_revision_and_audit(seeded, scenario):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    client = client_for(c)
    response = client.post("/api/v1/operations/analyses", json={
        "scenario": scenario, "storeId": "SA", "question": "核查问题",
    }, headers={"Idempotency-Key": "handling-analysis"})
    aid = response.json()["analysisId"]
    while asyncio.run(c.executor.execute()):
        pass
    records = client.get(f"/api/v1/operations/analyses/{aid}/records").json()
    item = records["items"][0]
    endpoint = f"/api/v1/operations/analyses/{aid}/records/{item['recordKey']}/handling"
    original = client.get(endpoint).json()
    assert original["record"]["recordId"] == item["recordId"]
    assert original["processing"]["revision"] == 0
    body = {"revision": 0, "state": "IN_PROGRESS", "note": "已核对来源单据，安排业务责任人补齐资料"}
    headers = {"Idempotency-Key": "save-handling"}
    saved = client.post(endpoint, json=body, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["processing"]["revision"] == 1
    assert client.post(endpoint, json=body, headers=headers).json() == saved.json()
    assert client.get(endpoint).json()["processing"]["note"] == body["note"]
    assert client.post(endpoint, json={**body, "note": "不同内容"}, headers=headers).status_code == 409
    assert client.post(endpoint, json=body, headers={"Idempotency-Key": "stale-version"}).status_code == 409
    changed = {**body, "revision": 1, "state": "PENDING_RECHECK"}
    assert client.post(endpoint, json=changed, headers={"Idempotency-Key": "recheck"}).status_code == 200
    page = client.get(f"/api/v1/operations/analyses/{aid}/records").json()
    assert page["items"][0]["processing"]["state"] == "PENDING_RECHECK"
    with seeded.db.uow() as session:
        events = list(session.scalars(select(AuditEvent).where(AuditEvent.event_type == "OPERATIONS_RECORD_HANDLED")))
        assert len(events) == 2 and all(row.details_json["sourceHash"] for row in events)
    forbidden = client_for(c, "support-b")
    assert forbidden.get(endpoint).status_code == 403
    assert forbidden.post(endpoint, json=changed, headers=headers).status_code == 403
    assert client.get(endpoint.replace(item["recordKey"], "does-not-exist")).status_code == 404
    with seeded.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).roles = ["EXECUTOR"]
    assert client.post(endpoint, json={**changed, "revision": 2},
                       headers={"Idempotency-Key": "role-denied"}).status_code == 403
    # A new publication invalidates handling of the old frozen source.
    bundle = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    fresh = copy.deepcopy(bundle)
    fresh["capturedAt"] = fresh["dataAsOf"] = "2026-11-13T00:00:00+08:00"
    publish_operations(c, seeded.scope, fresh)
    assert client.get(endpoint).status_code == 409
