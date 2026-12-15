from commerce_hub.infrastructure.mysql import ReplenishmentExecution
import asyncio
from datetime import timedelta
from decimal import Decimal
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.clock import utcnow, new_id
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AnalysisRun, AgentTask, FactRecord
from commerce_hub.modules.analysis.runtime.task_executor import TaskExecutor
from commerce_hub.modules.analysis.runtime.call_ledger import CallLedger
from commerce_hub.modules.analysis.runtime.semantic_runner import SemanticRunner
from tests.integration.test_gateway_ledger import model_request, call_binding, RemoteBoundary
from tests.integration.test_unified_graph import rp_request
from tests.integration.test_replenishment_api import approved_proposal


def cloud_module():
    spec = importlib.util.spec_from_file_location(
        "cloud_smoke", Path(__file__).parents[2] / "evals/unified_cloud.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.SMOKE_DATABASE_TARGET = ("127.0.0.1", 13309, "commerce_hub_agents")
    return mod


def test_sent_without_response_is_not_resent_after_lease_recovery(analysis_pair):
    x = analysis_pair
    e = TaskExecutor(x.db, x.store, x.settings)
    lease = e.claim_ready_task()
    ledger = CallLedger(x.db, x.store, x.settings)
    call = ledger.reserve(lease, model_request(), "cx-domain-explain", "DOMAIN_EXPLAIN", 1)
    attempt = ledger.reserve_attempt(lease, call["logicalCallId"], Decimal("0.05"), "SYNTHETIC")
    ledger.mark_sent(lease, call["logicalCallId"], attempt["attemptId"])
    with x.db.uow() as s:
        s.get(AgentTask, lease.binding["taskId"]).lease_until = utcnow() - timedelta(seconds=1)
    second = e.claim_ready_task()
    remote = RemoteBoundary()
    with pytest.raises(HubError, match="MODEL_NETWORK_UNCERTAIN"):
        asyncio.run(
            SemanticRunner(x.db, x.store, x.settings, remote).generate(model_request(), call_binding(second))
        )
    with x.db.uow() as s:
        budget = s.get(AnalysisRun, x.analysis_id).runtime_json["budget"]
        assert budget["physicalUsed"] == 1 and Decimal(budget["uncertainHold"]) == Decimal("0.05")
    assert not remote.sent


def test_expired_worker_cannot_fail_business_state(analysis_pair):
    x = analysis_pair
    e = TaskExecutor(x.db, x.store, x.settings)
    lease = e.claim_ready_task()
    with x.db.uow() as s:
        s.get(AgentTask, lease.binding["taskId"]).lease_until = utcnow() - timedelta(seconds=1)
    assert e.fail(lease, "STALE_LEASE") is False
    with x.db.uow() as s:
        assert s.get(AnalysisRun, x.analysis_id).state == "RUNNING"


def test_changed_inventory_version_blocks_approved_plan(seeded):
    x = seeded
    c, p = approved_proposal(x)
    with x.db.uow() as s:
        old = s.scalar(select(FactRecord).where(FactRecord.source_system == "SYNTHETIC_RP"))
        s.add(
            FactRecord(
                id=new_id(),
                tenant_id=old.tenant_id,
                environment=old.environment,
                store_id=old.store_id,
                source_system=old.source_system,
                source_id=old.source_id,
                source_version="new-business-version",
                kind="SKU",
                payload_ref=old.payload_ref,
                content_hash="0" * 64,
                observed_at=utcnow(),
            )
        )
    c.erp_action_adapter = lambda: (_ for _ in ()).throw(AssertionError("stale plan reached ERP"))
    with pytest.raises(HubError, match="SOURCE_CHANGED"):
        asyncio.run(c.executions.execute(x.scope, p["id"]))


def test_unknown_erp_submit_can_be_reconciled_without_another_post(seeded):
    from commerce_hub.modules.execution.adapters.actions.erp import ActionReceipt

    x = seeded
    c, p = approved_proposal(x)

    class ERP:
        async def create_plan(self, plan, key):
            return {"id": 99, "planNo": "RPA-PLAN-" + key}

        async def create(self, plan, key):
            return ActionReceipt(88, "RPA-" + key, "待提交")

        async def submit(self, receipt):
            raise TimeoutError("response lost after ERP accepted")

        async def reconcile(self, key, **kwargs):
            return {
                "state": "SUBMITTED",
                "order_sn": "RPA-" + key,
                "po_id": 88,
                "erp_status": "待审核",
                "approval_no": "approved",
            }

    c.erp_action_adapter = lambda: ERP()
    with pytest.raises(HubError, match="EXECUTION_RECONCILIATION_REQUIRED"):
        asyncio.run(c.executions.execute(x.scope, p["id"]))
    result = asyncio.run(c.executions.reconcile(x.scope, p["id"]))
    assert result["state"] == "SUCCEEDED" and result["poId"] == 88
    assert asyncio.run(c.executions.execute(x.scope, p["id"]))["idempotent"] is True


def test_demo_approver_has_a_different_password_from_other_store(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    with pytest.raises(HubError, match="INVALID_CREDENTIALS"):
        c.auth.login("support-approver", "synthetic-test-password")
    assert c.auth.login("support-approver", "synthetic-approver-password").scope.actor_id == "DEMO_APPROVER"


def test_replenishment_rejects_wrong_business_currency(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    req = rp_request(x)
    req["currency"] = "USD"
    with pytest.raises(HubError, match="BUSINESS_CURRENCY_NOT_SUPPORTED"):
        c.analyses.create(x.scope, req, "currency")


def test_current_report_rejects_another_release(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "release")["analysisId"]
    with x.db.uow() as s:
        s.get(AnalysisRun, aid).capability_release_id = "old-release"
    with pytest.raises(HubError, match="RELEASE_MISMATCH"):
        c.analyses.status(x.scope, aid)


def test_graph_trace_has_recoverable_business_steps(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "steps")["analysisId"]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(x.scope, aid)
    domain = next(t for t in view["traceSummary"] if t["role"] == "A03")
    assert [n["code"] for n in domain["nodes"]] == [
        "observe_snapshot",
        "route_intent",
        "calculate_metrics",
        "assess_quality",
        "form_candidate",
        "cloud_explanation",
    ]


def test_smoke_prepare_does_not_delete_pending_analysis(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "pending")["analysisId"]
    with pytest.raises(HubError, match="ACTIVE_WORK_PRESENT"):
        cloud_module().prepare(c)
    with x.db.uow() as s:
        assert s.get(AnalysisRun, aid) is not None


def test_smoke_drives_only_its_own_analysis(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    other = c.analyses.create(x.scope, rp_request(x), "other")["analysisId"]
    mine = c.analyses.create(x.scope, rp_request(x), "mine")["analysisId"]
    asyncio.run(cloud_module().drive_analysis(c, mine))
    with x.db.uow() as s:
        assert s.get(AnalysisRun, other).state == "PENDING"
        assert s.get(AnalysisRun, mine).state == "DEGRADED"


def test_smoke_rejects_erp_inventory_profile_before_sending():
    c = SimpleNamespace(
        settings=SimpleNamespace(
            provider_mode="real-model",
            billing_currency="CNY",
            source_mode="fixture",
            replenishment_source_mode="erp-readonly",
            rp_erp_write_enabled=False,
        )
    )
    with pytest.raises(HubError, match="REAL_SYNTHETIC_CNY_PROFILE_REQUIRED"):
        cloud_module().validate_profile(c)


def test_explicit_erp_capture_normalizes_and_freezes_source(seeded, monkeypatch):
    from commerce_hub.modules.integrations.replenishment_capture import capture
    from commerce_hub.modules.integrations.adapters.replenishment.erp_snapshot_reader import ErpSnapshotReader
    from tests.replenishment.test_erp_snapshot_reader import StubClient

    x = seeded
    settings = x.settings.model_copy(update={"replenishment_source_mode": "erp-readonly"})
    c = Container(settings, x.db, x.store)
    reader = ErpSnapshotReader(StubClient(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    asyncio.run(capture(c, x.scope, reader))
    req = rp_request(x)
    req["skuIds"] = ["SKT-AT-NV-M"]
    req["asOf"] = "2026-09-30T00:00:00Z"
    req["window"] = {"from": "2026-09-01T00:00:00Z", "to": "2026-09-30T00:00:00Z"}
    aid = c.analyses.create(x.scope, req, "capture")["analysisId"]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(x.scope, aid)
    assessment = view["assessment"]
    assert assessment["action"]["draftQuantity"] == "72"
    assert assessment["action"]["draftAmount"] == "4896.00"
    assert assessment["erp"]["snapshotMode"] == "LIVE"
    assert assessment["erp"]["dataAsOf"].startswith("2026-09-30")
    assert not any("离线样本" in text for text in assessment["limitations"])
    with pytest.raises(HubError, match="PROCUREMENT_DETAILS_REQUIRED"):
        c.proposals.create(x.scope, aid)
    proposal = c.proposals.create(
        x.scope, aid, {"warehouseName": "华东服装仓", "plannedArrival": "2026-10-14"}
    )
    assert proposal["quantity"] == "72" and proposal["amount"] == "4896.00"
    assert proposal["sourceMode"] == "erp-readonly"
    # ERP normalization canonicalizes trailing zeroes; preserve exact numeric meaning.
    assert proposal["erpPlanFields"]["daily_sales"] == "10"
    approver = c.auth.resolve_scope(c.auth.login("support-approver", "synthetic-approver-password").token)
    c.proposals.approve(approver, proposal["id"])
    from commerce_hub.modules.execution.adapters.actions.erp import ErpActionAdapter

    writes = []

    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def post(self, url, body):
            writes.append((url, body))
            if url == "/api/v1/replenishment":
                return {"id": 10, **body}
            if url == "/api/v1/purchase-orders":
                return {"id": 20, **body}
            return {"data": {"id": 20, "order_sn": writes[1][1]["order_sn"], "status_text": "待审核"}}

        async def get(self, url, params):
            return {
                "items": [
                    {"request_no": "AP-20", "business_type": "采购单", "business_no": params["business_no"]}
                ]
            }

        async def aclose(self):
            pass

    c.settings = c.settings.model_copy(update={"rp_erp_write_enabled": True})
    c.erp_action_adapter = lambda: ErpActionAdapter(Client())
    from commerce_hub.modules.integrations.adapters.replenishment import batch_reader

    class FreshReader(StubClient):
        async def aclose(self):
            pass

    monkeypatch.setattr(batch_reader, "BatchErpClient", lambda options: FreshReader())
    assert not writes
    receipt = asyncio.run(c.executions.execute(x.scope, proposal["id"]))
    assert receipt["state"] == "SUCCEEDED" and receipt["approvalNo"] == "AP-20"
    assert writes[0][1]["suggested_qty"] == 72 and writes[0][1]["daily_sales"] == 10.0
    assert writes[1][1]["source_plan_no"] == writes[0][1]["recommendation_no"]
    assert writes[1][1]["warehouse_name"] == "华东服装仓" and writes[1][1]["amount"] == "4896.00"


def test_customer_routes_reject_replenishment_and_evidence_link_is_readable(seeded):
    import httpx
    from commerce_hub.entrypoints.api.app import create_app

    x = seeded
    c = Container(x.settings, x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "scene-link")["analysisId"]

    async def run():
        while await c.executor.execute():
            pass
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            await client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"username": "support-a", "password": "synthetic-test-password"},
            )
            assert (await client.get(f"/analyses/{aid}/result")).json()["error"][
                "code"
            ] == "SCENARIO_MISMATCH"
            assert (await client.get(f"/analyses/{aid}")).json()["error"]["code"] == "SCENARIO_MISMATCH"
            report = (await client.get(f"/api/v1/replenishment/analyses/{aid}/report")).json()
            url = report["result"]["evidence"][0]["endpoint"]
            assert (await client.get(url)).status_code == 200

    asyncio.run(run())


def test_revoked_approver_after_create_prevents_submit(seeded):
    from commerce_hub.infrastructure.mysql import Actor
    from commerce_hub.modules.execution.adapters.actions.erp import ActionReceipt

    x = seeded
    c, p = approved_proposal(x)

    class ERP:
        async def create_plan(self, plan, key):
            return {"id": 99, "planNo": "RPA-PLAN-" + key}

        async def create(self, plan, key):
            with x.db.uow() as s:
                s.get(Actor, "APPROVER").store_ids = ["SX"]
            return ActionReceipt(88, "RPA-" + key, "待提交")

        async def submit(self, receipt):
            raise AssertionError("revoked approval reached submit")

    c.erp_action_adapter = lambda: ERP()
    with pytest.raises(HubError, match="EXECUTION_RECONCILIATION_REQUIRED"):
        asyncio.run(c.executions.execute(x.scope, p["id"]))
    with x.db.uow() as s:
        record = s.get(ReplenishmentExecution, p["id"])
        assert record.state == "UNKNOWN" and record.receipt["phase"] == "CREATED"
