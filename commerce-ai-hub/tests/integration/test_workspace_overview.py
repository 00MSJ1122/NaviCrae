import asyncio
import json

import httpx
from sqlalchemy import func, select

from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.infrastructure.mysql import AnalysisRun, AnalysisSnapshot
from tests.integration.test_unified_graph import rp_request


def test_workspace_overview_uses_authorized_real_records_without_creating_runs(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    rp = c.analyses.create(x.scope, rp_request(x), "overview-rp")["analysisId"]
    cx = c.analyses.create(x.scope, x.cases[0]["request"], "overview-cx")["analysisId"]

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000") as client:
            assert (await client.get("/api/v1/workspace/overview")).status_code == 401
            await client.post("/auth/login", headers={"Origin":"http://127.0.0.1:8000"}, json={"username":"support-a","password":"synthetic-test-password"})
            with x.db.uow() as session:
                before = session.scalar(select(func.count()).select_from(AnalysisRun))
            response = await client.get("/api/v1/workspace/overview")
            assert response.status_code == 200
            body = response.json()
            assert {item["id"] for item in body["items"]} == {rp}
            assert body["metrics"] == {"replenishment":1,"support":0,"finance":0,"advertising":0,"running":1,"pending":0,"attention":0,"completed":0}
            assert body["limit"] == 100
            assert all(item["sourceMode"] == "fixture" for item in body["items"])
            assert json.dumps(body).find("synthetic-test-password") == -1
            assert (await client.get("/workbench?view=overview")).status_code == 200
            detail = await client.get(f"/api/v1/replenishment/analyses/{rp}")
            assert detail.json()["skuId"] == "SKU-A"
            with x.db.uow() as session:
                assert session.scalar(select(func.count()).select_from(AnalysisRun)) == before
            await client.post("/auth/login", headers={"Origin":"http://127.0.0.1:8000"}, json={"username":"support-b","password":"synthetic-test-password"})
            other = (await client.get("/api/v1/workspace/overview")).json()
            assert other["items"] == []
            assert all(value == 0 for value in other["metrics"].values())

    asyncio.run(run())


def test_workspace_overview_omits_inaccessible_and_obsolete_snapshots(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    invalid_mode = c.analyses.create(x.scope, rp_request(x), "overview-old-mode")["analysisId"]
    revoked = c.analyses.create(x.scope, x.cases[0]["request"], "overview-revoked")["analysisId"]
    with x.db.uow() as session:
        session.get(AnalysisRun, invalid_mode).provider_mode = "real-model"
        row = session.get(AnalysisRun, revoked)
        snapshot = session.get(AnalysisSnapshot, row.snapshot_id)
        manifest = json.loads(json.dumps(snapshot.manifest_json))
        manifest["scope"]["authorizationEpoch"] = -1
        snapshot.manifest_json = manifest  # Integrity check must reject the altered manifest.

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000") as client:
            await client.post("/auth/login", headers={"Origin":"http://127.0.0.1:8000"}, json={"username":"support-a","password":"synthetic-test-password"})
            response = await client.get("/api/v1/workspace/overview")
            assert response.status_code == 200
            assert response.json()["items"] == []

    asyncio.run(run())
