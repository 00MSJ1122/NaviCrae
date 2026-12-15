import asyncio
import copy

import httpx
from sqlalchemy import select, func

from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.entrypoints.api.routers.replenishment_queue import ScanBody, scan
from commerce_hub.foundation.identity import hash_password
from commerce_hub.infrastructure.mysql import (
    Actor,
    AnalysisRun,
    ReplenishmentProposal,
    ReplenishmentExecution,
)
from commerce_hub.modules.integrations.inventory import fixture_bundle, bundle_version
from tests.integration.test_replenishment_data_quality import scoped_request
from tests.integration.test_replenishment_manual_inputs import drain


def test_scan_api_requires_session_csrf_and_authorized_store(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            url = "/api/v1/replenishment/scan"
            body = {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", "pageSize": 1}
            assert (await client.post(url, json=body)).status_code == 401
            login = await client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"username": "support-a", "password": "synthetic-test-password"},
            )
            h = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": login.json()["csrfToken"]}
            assert (await client.post(url, json=body)).status_code == 403
            assert (await client.post(url, headers=h, json={**body, "storeIds": ["SX"]})).status_code == 403
            response = await client.post(url, headers=h, json=body)
            assert response.status_code == 200, response.text
            data = response.json()
            assert len(data["items"]) == 1 and data["pagination"]["totalRows"] > 1
            assert data["summary"]["scannedRows"] > data["summary"]["candidateRows"]
            assert all(r["storeId"] == "SA" and r["inventoryContext"]["sourceVersion"] for r in data["items"])
            assert data["businessWrites"] == data["modelCalls"] == 0
            second = await client.post(url, headers=h, json={**body, "page": 2})
            assert second.status_code == 200 and second.json()["items"][0]["id"] != data["items"][0]["id"]
            assert (await client.post(url, headers=h, json={**body, "dateFrom": "bad"})).status_code == 400
            assert (
                await client.post(url, headers=h, json={**body, "dateTo": "2026-10-31"})
            ).status_code == 400

    asyncio.run(run())


def test_scan_uses_persisted_exact_store_warehouse_status_and_never_writes(seeded, monkeypatch):
    c = Container(seeded.settings, seeded.db, seeded.store)
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    for row in b["resources"]["inventory"]["records"]:
        if row["warehouseId"] == "W2":
            row["available"] = "1"
    from commerce_hub.modules.integrations import inventory

    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    aid = c.analyses.create(seeded.scope, scoped_request(c, b, bundle_version(b, [])), "queue-proposal")[
        "analysisId"
    ]
    asyncio.run(drain(c))
    p = c.proposals.create(seeded.scope, aid)
    query = ScanBody(dateFrom="2026-11-01", dateTo="2026-11-10", pageSize=1)

    def counts():
        with c.db.uow() as s:
            return [
                s.scalar(select(func.count()).select_from(model))
                for model in (AnalysisRun, ReplenishmentProposal, ReplenishmentExecution)
            ]

    before = counts()
    data = asyncio.run(scan(c, seeded.scope, query))
    first = data["items"][0]
    assert first["proposal"]["id"] == p["id"] and first["approvalState"] == "PENDING_APPROVAL"
    assert first["proposal"]["sourceCurrent"] and first["proposal"]["analysisReadable"]
    assert not first["proposal"]["canApprove"]  # Cannot approve own proposal.
    all_rows = asyncio.run(scan(c, seeded.scope, query.model_copy(update={"pageSize": 100})))["items"]
    other = next(r for r in all_rows if r["sku"] == first["sku"] and r["warehouseId"] == "W2")
    assert other["proposal"] is None and other["approvalState"] == "NOT_SUBMITTED"
    with c.db.uow() as s:
        s.add(
            Actor(
                id="QUEUE_APPROVER",
                username="queue-approver",
                password_hash=hash_password("test-approver"),
                tenant_id=seeded.scope.tenant_id,
                environment=seeded.scope.environment,
                store_ids=["SA"],
                roles=["APPROVER"],
                auth_epoch=1,
                enabled=True,
            )
        )
    approver = c.auth.resolve_scope(c.auth.login("queue-approver", "test-approver").token)
    other_view = asyncio.run(scan(c, approver, query))["items"][0]
    assert other_view["proposal"]["canApprove"] and not other_view["proposal"]["analysisReadable"]
    c.proposals.approve(approver, p["id"])
    reopened = Container(seeded.settings, seeded.db, seeded.store)
    data = asyncio.run(scan(reopened, seeded.scope, query.model_copy(update={"approvalState": "APPROVED"})))
    assert data["pagination"]["totalRows"] == 1 and data["items"][0]["approvalState"] == "APPROVED"
    assert data["items"][0]["proposal"]["canExecute"]
    assert counts() == before
    b["resources"]["inventory"]["records"][0]["available"] = "4"
    stale = asyncio.run(scan(c, approver, query.model_copy(update={"approvalState": "APPROVED"})))["items"][0]
    assert not stale["proposal"]["sourceCurrent"] and not stale["proposal"]["canApprove"]
    with c.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).auth_epoch += 1
    stale = asyncio.run(scan(c, approver, query.model_copy(update={"approvalState": "APPROVED"})))["items"][0]
    assert not stale["proposal"]["sourceCurrent"] and not stale["proposal"]["analysisReadable"]


def test_erp_reviewer_can_scan_only_mapped_authorized_stores_without_capture_rights(seeded, monkeypatch):
    import pytest
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.entrypoints.api.routers.replenishment_queue import scan_configuration
    from tests.integration.test_inventory_api import erp_snapshot

    c, owner, b, ref, allowed = erp_snapshot(seeded, monkeypatch)
    # Both owner and reviewer are limited to exactly the approved local stores.
    with c.db.uow() as s:
        s.add(
            Actor(
                id="QUEUE_ERP_APPROVER",
                username="queue-erp-approver",
                password_hash=hash_password("test-approver"),
                tenant_id=owner.tenant_id,
                environment=owner.environment,
                store_ids=["SA", "SB"],
                roles=["APPROVER"],
                auth_epoch=1,
                enabled=True,
            )
        )
    reviewer = c.auth.resolve_scope(c.auth.login("queue-erp-approver", "test-approver").token)
    cfg = asyncio.run(scan_configuration(c, reviewer))
    assert not cfg["canCapture"] and {s["id"] for s in cfg["stores"]} == {"SA", "SB"}
    data = asyncio.run(
        scan(c, reviewer, ScanBody(dateFrom="2026-11-01", dateTo="2026-11-10", storeIds=["SA"]))
    )
    assert data["items"] and data["permissions"]["approve"] and not data["permissions"]["create"]
    assert all(r["storeId"] == "SA" for r in data["items"])
    with pytest.raises(HubError, match="INVENTORY_STORE_DENIED"):
        asyncio.run(scan(c, reviewer, ScanBody(dateFrom="2026-11-01", dateTo="2026-11-10", storeIds=["SX"])))
    with c.db.uow() as s:
        s.get(Actor, reviewer.actor_id).roles = []
    with pytest.raises(HubError, match="INVENTORY_STORE_DENIED"):
        asyncio.run(scan_configuration(c, reviewer))
    with c.db.uow() as s:
        s.get(Actor, reviewer.actor_id).roles = ["APPROVER"]
        s.get(Actor, owner.actor_id).enabled = False
    with pytest.raises(HubError, match="INVENTORY_STORE_DENIED"):
        asyncio.run(scan_configuration(c, reviewer))


def test_admin_reads_other_employees_analysis_and_can_approve_own_current_queue(seeded, monkeypatch):
    import pytest
    from dataclasses import replace
    from commerce_hub.foundation.errors import HubError

    c = Container(seeded.settings, seeded.db, seeded.store)
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    from commerce_hub.modules.integrations import inventory

    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    aid = c.analyses.create(seeded.scope, scoped_request(c, b, bundle_version(b, [])), "admin-queue-service")["analysisId"]
    asyncio.run(drain(c))
    proposal = c.proposals.create(seeded.scope, aid)
    with c.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.roles = ["ADMIN"]
        session.get(Actor, "DEMO_APPROVER").roles = ["ADMIN"]
    query = ScanBody(dateFrom="2026-11-01", dateTo="2026-11-10", pageSize=100)
    data = asyncio.run(scan(c, seeded.scope, query))
    row = next(r for r in data["items"] if r["proposal"] and r["proposal"]["id"] == proposal["id"])
    assert data["permissions"] == {"actorId": seeded.scope.actor_id, "admin": True,
        "create": True, "approve": True, "execute": True}
    assert row["proposal"]["canApprove"] and row["proposal"]["analysisReadable"]
    admin = c.auth.resolve_scope(c.auth.login("support-approver", "synthetic-approver-password").token)
    assert c.analyses.status(admin, aid)["state"] in {"SUCCEEDED", "DEGRADED"}
    other_view = asyncio.run(scan(c, admin, query))
    other_row = next(r for r in other_view["items"] if r["proposal"] and r["proposal"]["id"] == proposal["id"])
    assert other_row["proposal"]["analysisReadable"]
    # ADMIN remains bounded by the caller's actual workspace and store access.
    with pytest.raises(HubError, match="ANALYSIS_ACCESS_DENIED"):
        c.analyses.status(replace(admin, store_ids=()), aid)
    with c.db.uow() as session:
        session.get(Actor, admin.actor_id).roles = ["APPROVER"]
    with pytest.raises(HubError, match="ANALYSIS_ACCESS_DENIED"):
        c.analyses.status(admin, aid)
    b["resources"]["inventory"]["records"][0]["available"] = "4"
    stale = asyncio.run(scan(c, seeded.scope, query))
    stale_row = next(r for r in stale["items"] if r["proposal"] and r["proposal"]["id"] == proposal["id"])
    assert not stale_row["proposal"]["canApprove"]
