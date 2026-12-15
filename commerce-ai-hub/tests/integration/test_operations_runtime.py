import asyncio
import json
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.paths import ROOT
from commerce_hub.foundation.errors import HubError


def request(store="SA", scenario="SUPPLY_OPERATIONS"):
    return {
        "scenario": scenario,
        "window": {"from": "2026-09-01T00:00:00+08:00", "to": "2026-09-30T00:00:00+08:00"},
        "asOf": "2026-09-30T00:00:00+08:00",
        "currency": "CNY",
        "businessTimezone": "Asia/Shanghai",
        "skuIds": [],
        "parameters": {"storeId": store, "question": "请核查业务风险和来源缺口", "language": "zh-CN"},
    }


def publish_demo(c, scope):
    from commerce_hub.modules.integrations.operations import publish_operations

    return publish_operations(
        c, scope, json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    )


@pytest.mark.parametrize(
    "scenario,role,codes",
    [("SUPPLY_OPERATIONS", "A03", {"08", "09", "10"}), ("SERVICE_OPERATIONS", "A09", {"11", "12", "13"})],
)
def test_operations_use_existing_agents_and_persisted_graph(seeded, scenario, role, codes):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    aid = c.analyses.create(seeded.scope, request(scenario=scenario), "ops-" + scenario)["analysisId"]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(seeded.scope, aid)
    assert view["state"] == "DEGRADED", view["requiredGaps"]
    assert view["assessment"]["scenario"] == scenario
    assert {x["code"] for x in view["assessment"]["stages"]} == codes
    assert any(t["role"] == role for t in view["traceSummary"])
    assert view["metrics"] and view["evidenceRefs"]
    assert view["usageSummary"]["logicalCalls"] > 0, view["assessment"]["notices"]
    if scenario == "SUPPLY_OPERATIONS":
        assert "findings" not in view["assessment"]["linkedFulfillment"]
        assert view["assessment"]["linkedFulfillment"]["nextScenario"] == "SERVICE_OPERATIONS"
    assert view["aiVerified"] is False
    assert any(n["code"] == "form_operations_candidate" for t in view["traceSummary"] for n in t["nodes"])


def test_operations_cross_store_denied_and_missing_source_not_fixture_fallback(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    with pytest.raises(HubError, match="OPERATIONS_STORE_DENIED"):
        c.analyses.create(seeded.scope, request("SX"), "other-store")
    live = Container(
        seeded.settings.model_copy(update={"operations_source_mode": "erp-readonly"}), seeded.db, seeded.store
    )
    with pytest.raises(HubError, match="OPERATIONS_CAPTURE_REQUIRED"):
        live.analyses.create(seeded.scope, request(), "live-no-capture")


def test_operations_missing_delivery_data_keeps_findings_but_sends_no_model(seeded):
    from commerce_hub.modules.integrations.operations import publish_operations

    c = Container(seeded.settings, seeded.db, seeded.store)
    b = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    b["resources"]["trackingEvents"] = {
        "status": "UNAVAILABLE",
        "coverage": "PARTIAL",
        "reason": "NO_LAST_MILE_SOURCE",
        "records": [],
    }
    publish_operations(c, seeded.scope, b)
    aid = c.analyses.create(seeded.scope, request(scenario="SERVICE_OPERATIONS"), "missing-delivery")[
        "analysisId"
    ]
    asyncio.run(c.executor.execute())
    view = c.analyses.result(seeded.scope, aid)
    assert view["state"] == "BLOCKED"
    assert view["usageSummary"]["logicalCalls"] == 0
    assert view["assessment"]["findings"]
    assert view["requiredGaps"]


def test_repeating_quality_ratio_remains_a_valid_metric(seeded):
    from commerce_hub.modules.integrations.operations import publish_operations

    c = Container(seeded.settings, seeded.db, seeded.store)
    b = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    b["resources"]["cohorts"]["records"][0]["maturedOrders"] = "3"
    publish_operations(c, seeded.scope, b)
    aid = c.analyses.create(seeded.scope, request(scenario="SERVICE_OPERATIONS"), "ratio")["analysisId"]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(seeded.scope, aid)
    assert view["state"] == "DEGRADED", view.get("stopReason")
    metric = next(m for m in view["metrics"] if m["metricCode"].startswith("quality_complaint_rate"))
    assert metric["value"] == "0.333333"


def test_single_store_cannot_publish_shared_supply(seeded):
    from commerce_hub.modules.integrations.operations import publish_operations

    c = Container(seeded.settings, seeded.db, seeded.store)
    b = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    b["sharedStoreIds"] = ["SA", "SX"]
    b["resources"]["purchaseOrders"]["scopeLevel"] = "TENANT_SHARED"
    with pytest.raises(HubError, match="OPERATIONS_SHARED_SCOPE_DENIED"):
        publish_operations(c, seeded.scope, b)


def test_normalizing_older_bundle_does_not_rewrite_evidence_identity(seeded):
    from sqlalchemy import select
    from commerce_hub.infrastructure.mysql import FactRecord
    from commerce_hub.foundation.clock import canonical

    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    with c.db.uow() as tx:
        row = tx.scalar(select(FactRecord).where(FactRecord.source_system == "SYNTHETIC_OPERATIONS"))
        old = json.loads(c.store.read_named(row.payload_ref))
        old.pop("queryWindow", None)
        artifact = c.store.put_immutable(canonical(old).encode())
        row.payload_ref = artifact.path
        row.content_hash = artifact.content_hash
        row.source_version = artifact.content_hash
    aid = c.analyses.create(seeded.scope, request(), "old-evidence")["analysisId"]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(seeded.scope, aid)
    assert view["state"] == "DEGRADED", view["stopReason"]
    assert view["evidenceRefs"]


def test_inventory_cross_system_check_does_not_claim_complete_from_one_system(seeded):
    from commerce_hub.modules.integrations.operations import publish_operations

    c = Container(seeded.settings, seeded.db, seeded.store)
    b = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    b["resources"]["inventory"]["records"] = [
        r for r in b["resources"]["inventory"]["records"] if r["system"] == "ERP"
    ]
    publish_operations(c, seeded.scope, b)
    req = request()
    req["parameters"]["modules"] = ["10"]
    aid = c.analyses.create(seeded.scope, req, "single-inventory-system")["analysisId"]
    asyncio.run(c.executor.execute())
    view = c.analyses.result(seeded.scope, aid)
    assert view["state"] == "BLOCKED"
    assert view["usageSummary"]["logicalCalls"] == 0
    assert any("CROSS_SYSTEM_STOCK_SOURCE_MISSING" in x["description"] for x in view["requiredGaps"])


def test_quality_trend_has_its_own_periods_and_replenishment_followup(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    aid = c.analyses.create(seeded.scope, request(scenario="SERVICE_OPERATIONS"), "quality-trend")[
        "analysisId"
    ]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(seeded.scope, aid)
    assert view["state"] == "DEGRADED", view["stopReason"]
    metrics = {m["metricCode"]: m for m in view["metrics"]}
    assert metrics["quality_rate_change:SKU-A"]["value"] == "0.05"
    assert metrics["quality_complaint_rate:SKU-A"]["value"] == "0.05"
    assert metrics["quality_rate_previous:SKU-A"]["window"]["to"].startswith("2026-08-30")
    assert view["assessment"]["linkedSupply"]["storeId"] == "SA"
    assert view["assessment"]["metricSourceBasis"]["quality_complaints:SKU-A"] == "MATURE_COHORT"


def test_quality_metrics_keep_cohort_period_and_sku(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    aid = c.analyses.create(seeded.scope, request(scenario="SERVICE_OPERATIONS"), "quality-period")[
        "analysisId"
    ]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(seeded.scope, aid)
    metrics = {m["metricCode"]: m for m in view["metrics"]}
    assert metrics["quality_rate_latest:SKU-A"]["window"] == metrics["quality_complaint_rate:SKU-A"]["window"]
    assert metrics["quality_complaints:SKU-A"]["grouping"]["skuId"] == "SKU-A"
