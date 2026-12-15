import asyncio
import json

import httpx
import pytest
from sqlalchemy import select

from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.foundation.clock import canonical, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.integrations.adapters.replenishment.erp_snapshot_reader import ErpSnapshotReader
from commerce_hub.modules.integrations.replenishment_capture import capture
from tests.replenishment.test_erp_snapshot_reader import StubClient
from tests.integration.test_unified_graph import rp_request


def publish_missing(x):
    c = Container(x.settings.model_copy(update={
        "replenishment_source_mode": "erp-readonly", "rp_erp_skus": "SKU-A"
    }), x.db, x.store)

    class Missing(StubClient):
        async def products(self, sku):
            return {**await super().products(sku), "pack": None, "lead_days": None, "warehouse": "入库仓"}

        async def replenishment(self, sku):
            return {}

        async def open_purchases(self, *args, **kwargs):
            return {"pending_qty": None}

    asyncio.run(capture(c, x.scope, ErpSnapshotReader(Missing(), ("SKU-A",), "2026-09-30")))
    return c


def complete_request(x, c):
    req = rp_request(x)
    with c.db.uow() as s:
        row = s.scalar(select(FactRecord).where(FactRecord.source_system == "TEACHING_ERP_SKU"))
        req["parameters"].update({
            "manualInputs": {"pack": "24", "dailyDemand": "10", "safetyDays": 7,
                             "leadDays": 14, "existingSupply": "0"},
            "manualInputReason": "采购负责人确认，销量按近三十天统计，确认无在途",
            "inputSourceVersion": row.source_version,
        })
    return req


async def drain(c):
    while await c.executor.execute():
        pass


def test_manual_completion_recomputes_freezes_evidence_and_keeps_source_guard(seeded):
    x = seeded
    c = publish_missing(x)
    aid = c.analyses.create(x.scope, rp_request(x), "missing-inputs")["analysisId"]
    asyncio.run(drain(c))
    view = c.analyses.result(x.scope, aid)
    assert view["assessment"]["dataStatus"] == "MISSING"
    assert view["assessment"]["action"]["draftQuantity"] is None
    assert len([f for f in view["assessment"]["inputFields"] if f["status"] != "READY"]) == 5
    with pytest.raises(HubError, match="METRIC_NOT_READY|ACTION_BLOCKED"):
        c.proposals.create(x.scope, aid)

    req = complete_request(x, c)
    filled = c.analyses.create(x.scope, req, "manual-inputs")["analysisId"]
    asyncio.run(drain(c))
    view = c.analyses.result(x.scope, filled)
    result = view["assessment"]
    assert result["dataStatus"] == "READY"
    assert result["action"]["draftQuantity"] == "144"  # (210 - 66 - 0), rounded by 24
    assert result["action"]["draftAmount"] == "9792.00"
    assert result["manualInputAudit"]["actorId"] == x.scope.actor_id
    assert result["manualInputAudit"]["values"]["existingSupply"] == "0"
    assert all(f["source"] == ("MANUAL" if f["key"] in req["parameters"]["manualInputs"] else "SOURCE")
               for f in result["inputFields"])
    proposal = c.proposals.create(x.scope, filled, {"plannedArrival": "2026-11-28", "purchaseUser": "ERP_BUYER", "taxRate": "0", "freight": "0", "otherFee": "0"})
    assert proposal["manualInputAudit"] == result["manualInputAudit"]
    assert proposal["erpPlanFields"]["daily_sales"] == "10"
    assert proposal["erpPlanFields"]["lead_days"] == 14
    assert Container(c.settings, x.db, x.store).proposals.get(x.scope, proposal["id"])["manualInputAudit"] == result["manualInputAudit"]

    with c.db.uow() as s:
        source = s.scalar(select(FactRecord).where(FactRecord.source_system == "TEACHING_ERP_SKU"))
        payload = json.loads(c.store.read_named(source.payload_ref))
        assert payload["dailyDemand"] is None and payload["existingSupply"] is None
        changed = c.store.put_immutable(canonical({**payload, "available": "60"}).encode())
        s.add(FactRecord(id=new_id(), tenant_id=source.tenant_id, environment=source.environment,
                         store_id=source.store_id, source_system=source.source_system, source_id=source.source_id,
                         source_version=changed.content_hash, kind="SKU", payload_ref=changed.path,
                         content_hash=changed.content_hash, observed_at=utcnow()))
    with pytest.raises(HubError, match="SOURCE_CHANGED"):
        asyncio.run(c.origin.check(x.scope, filled))


def test_manual_completion_rejects_partial_invalid_override_and_stale_source(seeded):
    x = seeded
    c = publish_missing(x)
    req = complete_request(x, c)
    for index, (patch, code) in enumerate([
        ({"manualInputs": {"pack": "24"}}, "MANUAL_INPUTS_REQUIRED"),
        ({"manualInputs": {"pack": "0"}}, "MANUAL_INPUT_INVALID"),
        ({"manualInputs": {"dailyDemand": "NaN"}}, "MANUAL_INPUT_INVALID"),
        ({"manualInputs": {"safetyDays": 1.5}}, "CONTRACT_INVALID"),
        ({"manualInputReason": "   "}, "MANUAL_INPUT_REASON_REQUIRED"),
        ({"inputSourceVersion": "old"}, "SOURCE_CHANGED"),
    ]):
        bad = json.loads(canonical(req))
        bad["parameters"].update(patch)
        with pytest.raises(HubError, match=code):
            c.analyses.create(x.scope, bad, "invalid-manual-" + str(index))

    with c.db.uow() as s:
        row = s.scalar(select(FactRecord).where(FactRecord.source_system == "TEACHING_ERP_SKU"))
        payload = json.loads(c.store.read_named(row.payload_ref))
        artifact = c.store.put_immutable(canonical({**payload, "dailyDemand": "8"}).encode())
        row.source_version = row.content_hash = artifact.content_hash
        row.payload_ref = artifact.path
        req["parameters"]["inputSourceVersion"] = artifact.content_hash
    with pytest.raises(HubError, match="MANUAL_INPUT_OVERRIDE_DENIED"):
        c.analyses.create(x.scope, req, "override-source")


def test_manual_completion_api_uses_session_and_does_not_write_erp(seeded):
    x = seeded
    c = publish_missing(x)
    aid = c.analyses.create(x.scope, rp_request(x), "manual-api-parent")["analysisId"]
    req = complete_request(x, c)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(c)),
                                    base_url="http://127.0.0.1:8000") as client:
            url = f"/api/v1/replenishment/analyses/{aid}/inputs"
            data = {"values": req["parameters"]["manualInputs"], "reason": "人工核对ERP资料"}
            assert (await client.post(url, json=data)).status_code == 401
            login = await client.post("/auth/login", headers={"Origin": "http://127.0.0.1:8000"},
                                      json={"username": "support-a", "password": "synthetic-test-password"})
            headers = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": login.json()["csrfToken"],
                       "Idempotency-Key": "manual-api-child"}
            invalid = await client.post(url, headers=headers, json={"values": {"pack": 0}, "reason": "test"})
            assert invalid.status_code == 400
            filled = await client.post(url, headers=headers, json=data)
            assert filled.status_code == 202
            await drain(c)
            report = await client.get(url.replace("/inputs", "").replace(aid, filled.json()["id"]) + "/report")
            assert report.status_code == 200
            assert report.json()["result"]["manualInputAudit"]["actorId"] == x.scope.actor_id

    asyncio.run(run())
