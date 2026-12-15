import asyncio
import httpx
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.foundation.identity import hash_password
from tests.integration.test_unified_graph import rp_request


def test_replenishment_api_requires_session_and_uses_shared_worker(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            assert (await client.get("/api/v1/replenishment/skus")).status_code == 401
            login = await client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"username": "support-a", "password": "synthetic-test-password"},
            )
            headers = {
                "Origin": "http://127.0.0.1:8000",
                "X-CSRF-Token": login.json()["csrfToken"],
                "Idempotency-Key": "api-rp",
            }
            response = await client.post(
                "/api/v1/replenishment/analyses",
                headers=headers,
                json={"skuId": "SKU-A", "question": "请解释补货数量"},
            )
            assert response.status_code == 202
            aid = response.json()["id"]
            while await c.executor.execute():
                pass
            report = await client.get(f"/api/v1/replenishment/analyses/{aid}/report")
            assert report.status_code == 200
            assert report.json()["result"]["action"]["draftQuantity"] == "20"
            assert len(report.json()["result"]["ruleBasis"]) >= 4
            assert report.json()["result"]["ruleBasis"][0]["evidenceIds"]
            assert report.json()["aiVerified"] is False
            assert report.json()["providerMode"] == "replay"

    asyncio.run(run())


def test_proposals_survive_restart_and_approval_comes_from_session(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "proposal-rp")["analysisId"]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    p = c.proposals.create(
        x.scope,
        aid,
        {"supplierName": "审批确认供应商", "warehouseName": "审批确认仓库", "plannedArrival": "2026-11-30"},
    )
    assert p["confirmedBy"] == "DEMO_A"
    assert p["permissions"] == {"actorId": "DEMO_A", "admin": False, "approve": False, "execute": True}
    assert Container(x.settings, x.db, x.store).proposals.get(x.scope, p["id"])["id"] == p["id"]
    with pytest.raises(HubError, match="APPROVER_MUST_DIFFER"):
        c.proposals.approve(x.scope, p["id"])
    with x.db.uow() as s:
        s.add(
            Actor(
                id="APPROVER",
                username="approver",
                password_hash=hash_password("synthetic-test-password"),
                tenant_id="DEMO_TA",
                environment="sandbox",
                store_ids=["SA"],
                roles=["APPROVER"],
                auth_epoch=1,
                enabled=True,
            )
        )
    approver = c.auth.resolve_scope(c.auth.login("approver", "synthetic-test-password").token)
    assert c.proposals.get(approver, p["id"])["permissions"] == {
        "actorId": "APPROVER", "admin": False, "approve": True, "execute": False
    }
    assert c.proposals.approve(approver, p["id"])["approvedBy"] == "APPROVER"
    assert c.proposals.create(x.scope, aid)["id"] == p["id"]
    frozen = c.proposals.create(x.scope, aid, {"warehouseName": "事后不同仓库"})
    assert frozen["supplierName"] == "审批确认供应商"
    assert frozen["warehouseName"] == "审批确认仓库"
    assert frozen["plannedArrival"] == "2026-11-30"
    from commerce_hub.infrastructure.mysql import ReplenishmentExecution

    with x.db.uow() as s:
        assert s.get(ReplenishmentExecution, p["id"]) is None
    with pytest.raises(HubError, match="ERP_WRITE_DISABLED"):
        asyncio.run(c.executions.execute(x.scope, p["id"]))


def approved_proposal(x):
    c = Container(x.settings.model_copy(update={"rp_erp_write_enabled": True}), x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "execute-rp")["analysisId"]

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    p = c.proposals.create(x.scope, aid, {'purchaseUser': 'test-buyer', 'taxRate': '0', 'freight': '0',
        'otherFee': '0', 'plannedArrival': '2026-12-01'})
    with x.db.uow() as s:
        s.add(
            Actor(
                id="APPROVER",
                username="approver",
                password_hash=hash_password("synthetic-test-password"),
                tenant_id="DEMO_TA",
                environment="sandbox",
                store_ids=["SA"],
                roles=["APPROVER"],
                auth_epoch=1,
                enabled=True,
            )
        )
    approver = c.auth.resolve_scope(c.auth.login("approver", "synthetic-test-password").token)
    c.proposals.approve(approver, p["id"])
    return c, p


def test_execution_reuses_durable_receipt_and_never_sends_twice(seeded):
    from commerce_hub.modules.execution.adapters.actions.erp import ActionReceipt

    x = seeded
    c, p = approved_proposal(x)
    events = []

    class ERP:
        async def create_plan(self, plan, key):
            events.append(("plan", key, str(plan.quantity)))
            return {"id": 321, "planNo": "RPA-PLAN-" + key}

        async def create(self, plan, key):
            assert plan.source_plan_no == "RPA-PLAN-" + key
            events.append(("create", key, str(plan.quantity)))
            return ActionReceipt(123, "RPA-" + key, "待提交")

        async def submit(self, receipt):
            events.append(("submit", receipt.po_id))
            return receipt.evolve(status="待审核", approval_no="synthetic-approval")

    c.erp_action_adapter = lambda: ERP()
    first = asyncio.run(c.executions.execute(x.scope, p["id"]))
    restarted = Container(c.settings, x.db, x.store)
    restarted.erp_action_adapter = lambda: (_ for _ in ()).throw(AssertionError("duplicate ERP send"))
    second = asyncio.run(restarted.executions.execute(x.scope, p["id"]))
    assert first["poId"] == 123 and second["idempotent"] is True
    assert first["planNo"] == "RPA-PLAN-" + p["id"] + "-v1"
    assert events == [("plan", p["id"] + "-v1", "20"), ("create", p["id"] + "-v1", "20"), ("submit", 123)]
    assert c.proposals.get(x.scope, p["id"])["execution"]["planId"] == 321


def test_live_adapter_refuses_demo_fixture_even_with_write_switch_enabled(seeded):
    x = seeded
    c = Container(x.settings.model_copy(update={"rp_erp_write_enabled": True}), x.db, x.store)
    with pytest.raises(HubError, match="ERP_SOURCE_REQUIRED"):
        c.erp_action_adapter()


def test_plan_created_then_permission_revoked_preserves_plan_and_blocks_order(seeded):
    x = seeded
    c, p = approved_proposal(x)

    class ERP:
        async def create_plan(self, plan, key):
            with x.db.uow() as s:
                s.get(Actor, "APPROVER").enabled = False
            return {"id": 321, "planNo": "RPA-PLAN-" + key}

        async def create(self, *args):
            raise AssertionError("order created after permission revoked")

    c.erp_action_adapter = lambda: ERP()
    with pytest.raises(HubError, match="EXECUTION_RECONCILIATION_REQUIRED"):
        asyncio.run(c.executions.execute(x.scope, p["id"]))
    view = Container(c.settings, x.db, x.store).proposals.get(x.scope, p["id"])
    assert view["execution"]["planId"] == 321
    assert view["execution"]["phase"] == "PLAN_CREATED"
    assert view["execution"]["error"] == "APPROVAL_ACCESS_REVOKED"
    with pytest.raises(HubError, match="EXECUTION_RECONCILIATION_REQUIRED"):
        asyncio.run(c.executions.execute(x.scope, p["id"]))


def test_approval_scope_revoked_before_execution_blocks_external_send(seeded):
    x = seeded
    c, p = approved_proposal(x)
    with x.db.uow() as s:
        s.get(Actor, "APPROVER").store_ids = ["SX"]
    c.erp_action_adapter = lambda: (_ for _ in ()).throw(AssertionError("must reject before external send"))
    with pytest.raises(HubError, match="APPROVAL_ACCESS_REVOKED"):
        asyncio.run(c.executions.execute(x.scope, p["id"]))


def test_admin_only_role_can_create_approve_own_and_execute_with_mock_erp(seeded):
    from commerce_hub.infrastructure.mysql import ReplenishmentExecution, AuditEvent
    from commerce_hub.modules.execution.adapters.actions.erp import ActionReceipt
    from sqlalchemy import select

    x = seeded
    with x.db.uow() as session:
        session.get(Actor, x.scope.actor_id).roles = ["ADMIN"]
    c = Container(x.settings.model_copy(update={"rp_erp_write_enabled": True}), x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "admin-self-approval")["analysisId"]

    async def drain():
        while await c.executor.execute():
            pass

    asyncio.run(drain())
    proposal = c.proposals.create(x.scope, aid, {"purchaseUser": "test-buyer", "taxRate": "0",
        "freight": "0", "otherFee": "0", "plannedArrival": "2026-12-01"})
    assert proposal["permissions"] == {"actorId": x.scope.actor_id, "admin": True, "approve": True, "execute": True}
    approved = c.proposals.approve(x.scope, proposal["id"])
    assert approved["approvedBy"] == approved["confirmedBy"] == x.scope.actor_id
    with x.db.uow() as session:
        assert session.get(ReplenishmentExecution, proposal["id"]) is None
        event = session.scalar(select(AuditEvent).where(AuditEvent.analysis_id == aid,
            AuditEvent.event_type == "PROPOSAL_APPROVED"))
        assert event.reason_code == "WORKSPACE_ADMIN"
        session.get(Actor, x.scope.actor_id).roles = ["ANALYST", "APPROVER", "EXECUTOR"]
    with pytest.raises(HubError, match="APPROVAL_ACCESS_REVOKED"):
        asyncio.run(c.executions.execute(x.scope, proposal["id"]))
    with x.db.uow() as session:
        session.get(Actor, x.scope.actor_id).roles = ["ADMIN"]
    calls = []

    class ERP:
        async def create_plan(self, plan, key):
            calls.append("plan")
            return {"id": 321, "planNo": "ADMIN-PLAN"}

        async def create(self, plan, key):
            calls.append("create")
            return ActionReceipt(123, "ADMIN-ORDER", "待提交")

        async def submit(self, receipt):
            calls.append("submit")
            return receipt.evolve(status="待审核", approval_no="mock-admin-approval")

    c.erp_action_adapter = lambda: ERP()
    assert asyncio.run(c.executions.execute(x.scope, proposal["id"]))["state"] == "SUCCEEDED"
    assert asyncio.run(c.executions.execute(x.scope, proposal["id"]))["idempotent"]
    assert calls == ["plan", "create", "submit"]
