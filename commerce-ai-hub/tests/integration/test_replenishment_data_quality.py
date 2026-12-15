import asyncio
import copy
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.entrypoints.api.routers.replenishment import request_for
from commerce_hub.foundation.clock import iso, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor, AuditEvent, ReplenishmentExecution
from commerce_hub.modules.integrations.inventory import (
    fixture_bundle,
    bundle_version,
    completed_bundles,
    load_bundles,
    publish_inventory,
)
from commerce_hub.modules.integrations.scoped_replenishment import scoped_row
from commerce_hub.modules.integrations.data_completion import save_completion
from commerce_hub.modules.integrations.replenishment_preflight import verify_before_submit
from tests.integration.test_inventory_api import erp_snapshot
from tests.integration.test_replenishment_manual_inputs import drain


def scoped_request(c, b, version, sku="TEE-R-M", warehouse="W1"):
    req = request_for(c, sku, "请分析当前店仓补货", b["stockObservedAt"])
    req["parameters"]["inventoryContext"] = {
        "storeId": "SA",
        "warehouseId": warehouse,
        "sourceVersion": version,
        "dateFrom": b["salesWindow"]["fromDate"],
        "dateTo": b["salesWindow"]["toDate"],
        "safetyDays": 7,
    }
    return req


def test_scoped_analysis_matches_explorer_and_late_arrivals_are_not_credited(seeded, monkeypatch):
    c = Container(seeded.settings, seeded.db, seeded.store)
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    from commerce_hub.modules.integrations import inventory

    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    req = scoped_request(c, b, bundle_version(b, []))
    explorer = scoped_row(b, req["parameters"]["inventoryContext"], "TEE-R-M")
    assert explorer["eligibleSupply"] == "4"  # 6 late + 4 overdue are excluded.
    aid = c.analyses.create(seeded.scope, req, "scoped-same-formula")["analysisId"]
    asyncio.run(drain(c))
    report = c.analyses.result(seeded.scope, aid)
    assert report["assessment"]["dataStatus"] == "READY"
    assert report["assessment"]["action"]["draftQuantity"] == explorer["metrics"]["replenishmentQty"]["value"]
    with c.db.uow() as s:
        _, m = c.analyses.authorize(s, seeded.scope, aid)
        fact = c.snapshots.read_fact(m["facts"][0], m["scope"], s)
        assert fact["storeId"] == "SA" and fact["warehouseId"] == "W1"
        assert fact["existingSupply"] == "4"
    c.analyses.create(seeded.scope, req, "same-scoped-fact-again")


def test_center_completion_is_audited_versioned_and_invalidates_old_analysis(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    b = fixture_bundle(seeded.scope, ["SA"])
    version = bundle_version(b, [])
    req = scoped_request(c, b, version, sku="TEE-R-L")
    aid = c.analyses.create(seeded.scope, req, "scoped-before-completion")["analysisId"]
    asyncio.run(drain(c))
    context = req["parameters"]["inventoryContext"]
    row = scoped_row(b, context, "TEE-R-L")
    # TEE-R-L lacks price; it must remain blocked until an analyst confirms it.
    assert row["unitCost"] is None
    assert c.analyses.result(seeded.scope, aid)["assessment"]["action"]["draftQuantity"] is None
    saved = save_completion(
        c,
        seeded.scope,
        b,
        version,
        row,
        {"unitCost": "0", "supplierName": "人工确认供应商"},
        "合同确认零价样品",
    )
    assert saved["values"]["unitCost"] == "0"
    assert saved["actorId"] == seeded.scope.actor_id
    with pytest.raises(HubError, match="SOURCE_CHANGED"):
        asyncio.run(c.origin.check(seeded.scope, aid))
    enriched = completed_bundles(c, seeded.scope, [b], [])[0]
    row2 = scoped_row(enriched, context, "TEE-R-L")
    assert row2["unitCost"] == "0"
    with pytest.raises(HubError, match="MANUAL_INPUT_OVERRIDE_DENIED"):
        save_completion(c, seeded.scope, enriched, version, row2, {"available": "0"}, "不得覆盖来源")
    save_completion(
        c, seeded.scope, enriched, version, row2, {"inspected": 20, "defective": 0}, "质检实测无次品"
    )
    enriched = completed_bundles(c, seeded.scope, [b], [])[0]
    assert scoped_row(enriched, context, "TEE-R-L")["metrics"]["defectRate"]["value"] == "0"
    with c.db.uow() as s:
        assert len(list(s.scalars(select(AuditEvent).where(AuditEvent.event_type == "DATA_COMPLETED")))) == 2


def test_center_api_and_scoped_analysis_share_values_and_session(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            url = "/api/v1/replenishment/inventory/completion-center"
            assert (
                await client.post(url, json={"dateFrom": "2026-11-01", "dateTo": "2026-11-10"})
            ).status_code == 401
            login = await client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"username": "support-a", "password": "synthetic-test-password"},
            )
            h = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": login.json()["csrfToken"]}
            center = await client.post(
                url, headers=h, json={"dateFrom": "2026-11-01", "dateTo": "2026-11-10"}
            )
            assert center.status_code == 200, center.text
            item = next(
                r for r in center.json()["items"] if r["sku"] == "TEE-R-L" and r["warehouseId"] == "W1"
            )
            missing = {i["key"]: i for i in item["issues"]}
            assert "unitCost" in missing and missing["unitCost"]["impact"] == "采购金额"
            assert center.json()["capturedAt"] and center.json()["businessWrites"] == 0
            body = {k: item[k] for k in ("sku", "storeId", "warehouseId", "sourceVersion")}
            body.update(dateFrom="2026-11-01", dateTo="2026-11-10", values={"unitCost": "5"}, reason="合同价")
            saved = await client.post("/api/v1/replenishment/inventory/completions", headers=h, json=body)
            assert saved.status_code == 200, saved.text
            context = {k: body[k] for k in ("storeId", "warehouseId", "sourceVersion", "dateFrom", "dateTo")}
            context["safetyDays"] = 7
            response = await client.post(
                "/api/v1/replenishment/analyses",
                headers={**h, "Idempotency-Key": "scoped-api"},
                json={"skuId": item["sku"], "inventoryContext": context},
            )
            assert response.status_code == 202, response.text
            await drain(c)
            report = await client.get("/api/v1/replenishment/analyses/" + response.json()["id"] + "/report")
            assert report.status_code == 200, report.text
            assert report.json()["result"]["manualInputAudit"]["values"]["unitCost"] == "5"

    asyncio.run(run())


def fresh_live(seeded, monkeypatch):
    c, scope, b, _, _ = erp_snapshot(seeded, monkeypatch)
    c = Container(
        c.settings.model_copy(
            update={
                "replenishment_source_mode": "erp-readonly",
                "rp_erp_skus": "TEE-R-M",
                "rp_erp_write_enabled": True,
            }
        ),
        c.db,
        c.store,
    )
    b["capturedAt"] = iso(utcnow())
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    ref = publish_inventory(c, scope, b)
    return c, scope, b, ref


def test_stale_collection_blocks_new_analysis(seeded, monkeypatch):
    c, scope, b, ref = fresh_live(seeded, monkeypatch)
    b["capturedAt"] = iso(utcnow() - timedelta(days=2))
    # Existing test fixture is older than this source, so stale remains latest.
    with c.db.uow() as s:
        from commerce_hub.infrastructure.mysql import FactRecord

        for r in s.scalars(select(FactRecord).where(FactRecord.kind == "PRODUCT_INVENTORY")):
            r.observed_at = utcnow() - timedelta(days=3)
    ref = publish_inventory(c, scope, b)
    with pytest.raises(HubError, match="SOURCE_STALE"):
        c.analyses.create(scope, scoped_request(c, b, ref["version"]), "stale-scoped")


def test_live_mode_requires_store_warehouse_context_for_old_and_new_analysis(seeded):
    from commerce_hub.modules.integrations.replenishment_snapshots import guard_current
    from tests.integration.test_unified_graph import rp_request

    c = Container(seeded.settings, seeded.db, seeded.store)
    request = rp_request(seeded)
    frozen = c.snapshots.freeze(request, seeded.scope, c.settings.release_id)
    with c.db.uow() as session:
        manifest = c.snapshots.read(frozen, seeded.scope.to_wire(), session)
    c.snapshots.settings = c.settings.model_copy(
        update={"operations_source_mode": "erp-readonly", "replenishment_source_mode": "erp-readonly"}
    )
    with pytest.raises(HubError, match="INVENTORY_CONTEXT_REQUIRED"):
        c.snapshots.freeze(request, seeded.scope, c.settings.release_id)
    with c.db.uow() as session:
        with pytest.raises(HubError, match="INVENTORY_CONTEXT_REQUIRED"):
            guard_current(c.snapshots, manifest, session)


@pytest.mark.parametrize("scenario", ["SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"])
def test_store_context_guard_does_not_block_operations_sources(seeded, scenario):
    from commerce_hub.modules.integrations.replenishment_snapshots import guard_current
    from tests.integration.test_operations_runtime import publish_demo, request

    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    frozen = c.snapshots.freeze(request(scenario=scenario), seeded.scope, c.settings.release_id)
    with c.db.uow() as session:
        manifest = c.snapshots.read(frozen, seeded.scope.to_wire(), session)
    c.snapshots.settings = c.settings.model_copy(
        update={"operations_source_mode": "erp-readonly", "replenishment_source_mode": "erp-readonly"}
    )
    with c.db.uow() as session:
        guard_current(c.snapshots, manifest, session)


def test_remote_preflight_detects_changes_before_any_order_write(seeded, monkeypatch):
    from commerce_hub.modules.integrations.adapters.teaching_erp import inventory
    from commerce_hub.modules.integrations import replenishment_preflight

    c, scope, b, ref = fresh_live(seeded, monkeypatch)
    # Live ERP warehouse identifiers are numeric; keep the immutable row context valid.
    for resource in b["resources"].values():
        for row in resource["records"]:
            if row.get("warehouseId") == "W1":
                row["warehouseId"] = "1"
    for row in b["resources"]["warehouses"]["records"]:
        if row["id"] == "W1":
            row["id"] = "1"
    ref = publish_inventory(c, scope, b)
    req = scoped_request(c, b, ref["version"], warehouse="1")
    aid = c.analyses.create(scope, req, "before-preflight")["analysisId"]
    asyncio.run(drain(c))
    p = c.proposals.create(scope, aid, procurement={"plannedArrival":"2026-11-20","purchaseUser":"ERP_BUYER","taxRate":"0","freight":"0","otherFee":"0"})
    with c.db.uow() as s:
        approver = s.get(Actor, "DEMO_APPROVER")
        approver.store_ids = list(scope.store_ids)
    approver_scope = c.auth.resolve_scope(
        c.auth.login("support-approver", "synthetic-approver-password").token
    )
    c.proposals.approve(approver_scope, p["id"])
    monkeypatch.setattr(
        c, "erp_action_adapter", lambda: (_ for _ in ()).throw(AssertionError("ERP write invoked"))
    )
    changed = copy.deepcopy(b)
    changed["capturedAt"] = iso(utcnow())
    changed["resources"]["inventory"]["records"][0]["available"] = "3"

    class Client:
        def __init__(self, settings):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def collect(*args):
        return [changed]

    async def origin(*args, **kwargs):
        pass

    monkeypatch.setattr(inventory, "InventoryClient", Client)
    monkeypatch.setattr(inventory, "collect_inventory", collect)
    monkeypatch.setattr(replenishment_preflight, "verify_before_submit", verify_before_submit)
    from commerce_hub.modules.integrations import inventory as snapshots

    monkeypatch.setattr(snapshots, "verify_inventory_origin", origin)
    with pytest.raises(HubError, match="ERP_FACTS_CHANGED"):
        asyncio.run(c.executions.execute(scope, p["id"]))
    with c.db.uow() as s:
        assert s.get(ReplenishmentExecution, p["id"]) is None
    _, latest = load_bundles(c, scope, ["SA"])
    assert latest[0]["version"] != ref["version"]


def test_remote_preflight_unchanged_passes_and_read_failure_blocks(seeded, monkeypatch):
    from commerce_hub.modules.integrations.adapters.teaching_erp import inventory
    from commerce_hub.modules.integrations import inventory as snapshots

    c, scope, b, ref = fresh_live(seeded, monkeypatch)
    req = scoped_request(c, b, ref["version"])
    frozen = c.snapshots.freeze(req, scope, c.settings.release_id)
    with c.db.uow() as s:
        manifest = c.snapshots.read(frozen, scope.to_wire(), s)
    fresh = copy.deepcopy(b)
    fresh["capturedAt"] = iso(utcnow())
    fail = False

    class Client:
        def __init__(self, settings):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def collect(*args):
        if fail:
            raise RuntimeError("read failed")
        return [fresh]

    async def origin(*args, **kwargs):
        pass

    monkeypatch.setattr(inventory, "InventoryClient", Client)
    monkeypatch.setattr(inventory, "collect_inventory", collect)
    monkeypatch.setattr(snapshots, "verify_inventory_origin", origin)
    result = asyncio.run(verify_before_submit(c, scope, manifest, {"sku": "TEE-R-M"}))
    assert result["checkedAt"] and result["storeId"] == "SA"
    fail = True
    with pytest.raises(HubError, match="ERP_RECHECK_FAILED"):
        asyncio.run(verify_before_submit(c, scope, manifest, {"sku": "TEE-R-M"}))


def test_shared_source_attribution_is_unique_and_audited(seeded, monkeypatch):
    from commerce_hub.entrypoints.api.routers.inventory import AttributionRequest
    from commerce_hub.modules.integrations.replenishment_attribution import save_attribution, apply_attributions
    from commerce_hub.foundation.clock import digest

    c, scope, b, _, _ = erp_snapshot(seeded, monkeypatch)
    b["capturedAt"] = iso(utcnow())
    issue = {"id": digest(["TENANT_SHARED", "PO-42:0"]), "sourceType": "purchase-orders",
             "sourceId": "PO-42:0", "sku": "TEE-R-M", "storeId": "TENANT_SHARED",
             "warehouseId": None, "reason": "共享归属未知", "status": "PENDING", "sourceHash": digest(["PO-42", 8])}
    b["attributionIssues"] = [issue]
    version = publish_inventory(c, scope, b)["version"]
    body = AttributionRequest(issueId=issue["id"], sourceHash=issue["sourceHash"], sourceVersion=version,
                              captureStoreId="SA", storeId="SA", warehouseId="W1", sku="TEE-R-M",
                              quantity="8", eta="2026-11-15T10:00:00+08:00", reason="采购核对确认全部归属一店北仓")
    saved = save_attribution(c, scope, b, version, body)
    assert saved["actorId"] == scope.actor_id
    assigned = apply_attributions(c, scope, b)
    assert assigned["attributionIssues"] == []
    assert any(r["id"] == "manual-attribution:" + issue["id"] for r in assigned["resources"]["arrivals"]["records"])
    with pytest.raises(HubError, match="ATTRIBUTION_ALREADY_CONFIRMED"):
        save_attribution(c, scope, b, version, body.model_copy(update={"storeId": "SB"}))
    other = copy.deepcopy(b)
    other["storeIds"] = ["SB"]
    other["resources"]["arrivals"]["records"] = []
    assert apply_attributions(c, scope, other)["resources"]["arrivals"]["records"] == []
    changed = copy.deepcopy(b)
    changed["attributionIssues"][0]["sourceHash"] = digest(["PO-42", 9])
    assert len(apply_attributions(c, scope, changed)["attributionIssues"]) == 1


def test_center_hides_record_after_all_missing_fields_are_completed(seeded):
    from tests.integration.test_api_reports import client_for

    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    body = {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", "skus": ["TEE-R-L"]}
    url = "/api/v1/replenishment/inventory/completion-center"
    before = client.post(url, json=body).json()
    item = next(i for i in before["items"] if i["warehouseId"] == "W1")
    values = {"unitCost": "0", "currency": "CNY", "supplierName": "核实供应商", "inspected": 20, "defective": 0}
    assert set(values) == {field["key"] for field in item["issues"]}
    completed = client.post("/api/v1/replenishment/inventory/completions", json={
        **{key: item[key] for key in ("sku", "storeId", "warehouseId", "sourceVersion")},
        "dateFrom": body["dateFrom"], "dateTo": body["dateTo"], "values": values, "reason": "全部缺失项已核对"})
    assert completed.status_code == 200, completed.text
    after = client.post(url, json=body).json()
    assert after["pagination"]["totalRows"] == 0
    assert after["items"] == []
    query = client.post("/api/v1/replenishment/inventory/query", json=body).json()
    assert query["rows"][0]["unitCost"] == "0"
    assert query["rows"][0]["inspected"] == "20"


def test_observation_only_recapture_preserves_report_queue_and_admin_approval(seeded, monkeypatch):
    from commerce_hub.entrypoints.api.routers.replenishment_queue import ScanBody, scan
    from commerce_hub.infrastructure.mysql import ReplenishmentProposal

    c, scope, b, ref = fresh_live(seeded, monkeypatch)
    with c.db.uow() as session:
        session.get(Actor, scope.actor_id).roles = ["ADMIN"]
    for name in ("inventory", "batches"):
        for row in b["resources"][name]["records"]:
            row["asOf"] = b["stockObservedAt"]
    ref = publish_inventory(c, scope, b)
    req = scoped_request(c, b, ref["version"])
    aid = c.analyses.create(scope, req, "recapture-identical")["analysisId"]
    asyncio.run(drain(c))
    procurement = {"plannedArrival": "2026-11-28", "purchaseUser": "ERP_BUYER", "taxRate": "0.13", "freight": "12", "otherFee": "0"}
    proposal = c.proposals.create(scope, aid, procurement)
    fresh = copy.deepcopy(b)
    fresh["capturedAt"] = iso(utcnow())
    observed = iso(utcnow())
    fresh["stockObservedAt"] = observed
    for name in ("inventory", "batches"):
        for row in fresh["resources"][name]["records"]:
            row["asOf"] = observed
    # Keep the business date unchanged so the refresh cannot change order dates.
    fresh["stockObservedAt"] = b["stockObservedAt"][:10] + "T12:30:00+08:00"
    new_ref = publish_inventory(c, scope, fresh)
    assert new_ref["version"] != ref["version"]
    asyncio.run(c.origin.check(scope, aid))
    view = c.proposals.get(scope, proposal["id"])
    assert view["sourceCurrent"] and view["sourceError"] is None
    assert view["inventoryContext"] == req["parameters"]["inventoryContext"]
    data = asyncio.run(scan(c, scope, ScanBody(dateFrom=b["salesWindow"]["fromDate"], dateTo=b["salesWindow"]["toDate"], storeIds=["SA"], pageSize=100)))
    row = next(r for r in data["items"] if r["proposal"] and r["proposal"]["id"] == proposal["id"])
    assert row["proposal"]["sourceCurrent"] and row["proposal"]["canApprove"]
    approved = c.proposals.approve(scope, proposal["id"])
    assert approved["state"] == "APPROVED"
    with c.db.uow() as session:
        assert session.get(ReplenishmentProposal, proposal["id"]).plan["freight"] == "12"
        assert session.get(ReplenishmentExecution, proposal["id"]) is None


@pytest.mark.parametrize("change", ["available", "price", "arrival", "coverage", "order_date", "batch_alignment", "stale"])
def test_recapture_never_hides_changed_facts_or_expiry(seeded, monkeypatch, change):
    from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

    c, scope, b, ref = fresh_live(seeded, monkeypatch)
    # Align batch clocks before freezing, so a later mismatch changes the result.
    for name in ("inventory", "batches"):
        for row in b["resources"][name]["records"]:
            row["asOf"] = b["stockObservedAt"]
    ref = publish_inventory(c, scope, b)
    req = scoped_request(c, b, ref["version"])
    frozen = c.snapshots.freeze(req, scope, c.settings.release_id)
    fresh = copy.deepcopy(b)
    fresh["capturedAt"] = iso(utcnow())
    if change == "available":
        fresh["resources"]["inventory"]["records"][0]["available"] = "3"
    elif change == "price":
        fresh["resources"]["products"]["records"][0]["unitCost"] = "99"
    elif change == "arrival":
        fresh["resources"]["arrivals"]["records"][0]["eta"] = "2026-12-31T00:00:00+08:00"
    elif change == "coverage":
        fresh["resources"]["inventory"]["coverage"] = "PARTIAL"
    elif change == "order_date":
        fresh["stockObservedAt"] = "2026-11-17T00:00:00+08:00"
    elif change == "batch_alignment":
        for row in fresh["resources"]["batches"]["records"]:
            row["asOf"] = "2026-11-12T00:00:00+08:00"
    else:
        fresh["capturedAt"] = iso(utcnow() - timedelta(days=2))
        with c.db.uow() as session:
            from commerce_hub.infrastructure.mysql import FactRecord
            for row in session.scalars(select(FactRecord).where(FactRecord.kind == "PRODUCT_INVENTORY")):
                row.observed_at = utcnow() - timedelta(days=3)
    publish_inventory(c, scope, fresh)
    with c.db.uow() as session:
        manifest = c.snapshots.read(frozen, scope.to_wire(), session)
        with pytest.raises(HubError, match="SOURCE_STALE" if change == "stale" else "SOURCE_CHANGED"):
            guard_current(c.snapshots, manifest, session)


def test_recapture_does_not_reuse_version_bound_completions(seeded, monkeypatch):
    from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

    c, scope, b, ref = fresh_live(seeded, monkeypatch)
    req = scoped_request(c, b, ref["version"], sku="TEE-R-L")
    context = req["parameters"]["inventoryContext"]
    save_completion(c, scope, b, ref["version"], scoped_row(b, context, "TEE-R-L"), {"unitCost": "5"}, "合同核实单价")
    frozen = c.snapshots.freeze(req, scope, c.settings.release_id)
    fresh = copy.deepcopy(b)
    fresh["capturedAt"] = iso(utcnow())
    publish_inventory(c, scope, fresh)
    with c.db.uow() as session:
        manifest = c.snapshots.read(frozen, scope.to_wire(), session)
        with pytest.raises(HubError, match="SOURCE_CHANGED"):
            guard_current(c.snapshots, manifest, session)


def test_equivalent_recapture_still_checks_frozen_fact_revocation(seeded, monkeypatch):
    from commerce_hub.infrastructure.mysql import FactRecord
    from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

    c, scope, b, ref = fresh_live(seeded, monkeypatch)
    frozen = c.snapshots.freeze(scoped_request(c, b, ref["version"]), scope, c.settings.release_id)
    fresh = copy.deepcopy(b)
    fresh["capturedAt"] = iso(utcnow())
    publish_inventory(c, scope, fresh)
    with c.db.uow() as session:
        manifest = c.snapshots.read(frozen, scope.to_wire(), session)
        session.get(FactRecord, manifest["sourceFacts"][0]["id"]).revoked = True
    with c.db.uow() as session:
        with pytest.raises(HubError, match="FACT_ACCESS_DENIED"):
            guard_current(c.snapshots, manifest, session)
