import asyncio
import httpx
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from tests.integration.test_operations_runtime import publish_demo


def test_operations_api_store_source_and_scenario_are_bound(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            assert (await client.get("/api/v1/operations/config")).status_code == 401
            login = await client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"username": "support-a", "password": "synthetic-test-password"},
            )
            headers = {
                "Origin": "http://127.0.0.1:8000",
                "X-CSRF-Token": login.json()["csrfToken"],
                "Idempotency-Key": "ops-api",
            }
            config = (await client.get("/api/v1/operations/config")).json()
            assert config["sourceMode"] == "fixture" and [x["id"] for x in config["stores"]] == ["SA"]
            forbidden = await client.post(
                "/api/v1/operations/analyses",
                headers=headers,
                json={"storeId": "SX", "scenario": "SUPPLY_OPERATIONS", "question": "核查"},
            )
            assert forbidden.status_code == 403
            created = await client.post(
                "/api/v1/operations/analyses",
                headers=headers,
                json={"storeId": "SA", "scenario": "SUPPLY_OPERATIONS", "question": "核查"},
            )
            assert created.status_code == 202
            aid = created.json()["analysisId"]
            while await c.executor.execute():
                pass
            report = (await client.get(f"/api/v1/operations/analyses/{aid}/result")).json()
            assert report["assessment"]["storeId"] == "SA"
            assert report["scenario"] == "SUPPLY_OPERATIONS"
            assert report["evidenceRefs"]
            records = (await client.get(f"/api/v1/operations/analyses/{aid}/records?pageSize=2")).json()
            assert records["storeId"] == "SA"
            assert len(records["items"]) == 2
            assert records["pagination"]["totalRows"] > 2
            assert all(item["problems"] for item in records["items"])
            assert (await client.get(f"/analyses/{aid}/result")).status_code == 409

    asyncio.run(run())


def test_business_query_window_is_not_replaced_by_capture_month(seeded):
    import json
    from commerce_hub.foundation.paths import ROOT
    from commerce_hub.modules.integrations.operations import publish_operations
    from commerce_hub.entrypoints.api.routers.operations import AnalysisBody, request_for_operations

    c = Container(seeded.settings, seeded.db, seeded.store)
    b = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    b["dataAsOf"] = "2026-11-13T00:00:00+08:00"
    b["capturedAt"] = b["dataAsOf"]
    b["queryWindow"] = {"fromDate": "2026-09-01", "toDate": "2026-09-30"}
    publish_operations(c, seeded.scope, b)
    req = request_for_operations(
        c, seeded.scope, AnalysisBody(scenario="SERVICE_OPERATIONS", storeId="SA", question="核查")
    )
    assert req["window"] == {"from": "2026-08-31T16:00:00Z", "to": "2026-09-30T15:59:59.999999Z"}
    assert req["asOf"] == "2026-11-13T00:00:00+08:00"


def test_complete_record_pages_keep_frozen_source_and_authorization(seeded):
    import copy
    import json
    from commerce_hub.foundation.paths import ROOT
    from commerce_hub.infrastructure.mysql import FactRecord
    from commerce_hub.modules.integrations.operations import publish_operations
    from tests.integration.test_operations_runtime import request

    c = Container(seeded.settings, seeded.db, seeded.store)
    bundle = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    template = bundle["resources"]["inventory"]["records"][0]
    bundle["resources"]["inventory"]["records"] = [
        {**template, "id": f"inventory:{i:04}", "sku": f"SKU-{i:04}", "reserved": None}
        for i in range(257)
    ]
    publish_operations(c, seeded.scope, bundle)
    req = request()
    req["parameters"]["modules"] = ["10"]
    aid = c.analyses.create(seeded.scope, req, "record-pages")["analysisId"]
    asyncio.run(c.executor.execute())
    view = c.analyses.result(seeded.scope, aid)
    assert len(view["assessment"]["gaps"]) == 200

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            await client.post("/auth/login", headers={"Origin": "http://127.0.0.1:8000"},
                              json={"username": "support-a", "password": "synthetic-test-password"})
            endpoint = f"/api/v1/operations/analyses/{aid}/records"
            first = (await client.get(endpoint + "?page=1&pageSize=100")).json()
            assert first["pagination"]["totalRows"] == 257
            assert len(first["items"]) == 100
            assert "预留库存" in str(first["items"][0]["problems"])
            second = (await client.get(endpoint + "?page=2&pageSize=100")).json()
            last = (await client.get(endpoint + "?page=3&pageSize=100")).json()
            assert len(last["items"]) == 57
            assert len({item["recordId"] for page in [first, second, last] for item in page["items"]}) == 257
            assert (await client.get(endpoint + "?page=2&pageSize=100")).json() == second
            assert (await client.get(endpoint + "?page=0")).status_code == 400
            assert (await client.get(endpoint + "?pageSize=101")).status_code == 400
            await client.post("/auth/login", headers={"Origin": "http://127.0.0.1:8000"},
                              json={"username": "support-b", "password": "synthetic-test-password"})
            assert (await client.get(endpoint)).status_code == 403
            await client.post("/auth/login", headers={"Origin": "http://127.0.0.1:8000"},
                              json={"username": "support-a", "password": "synthetic-test-password"})
            # Preserve the existing source-change guard, rather than mixing new rows into old pages.
            newer = copy.deepcopy(bundle)
            newer["capturedAt"] = newer["dataAsOf"] = "2026-11-13T00:00:00+08:00"
            newer["resources"]["inventory"]["records"] = []
            publish_operations(c, seeded.scope, newer)
            changed = await client.get(endpoint)
            assert changed.status_code == 409 and changed.json()["error"]["code"] == "SOURCE_CHANGED"
            with c.db.uow() as session:
                _, manifest = c.analyses.authorize(session, seeded.scope, aid)
                session.get(FactRecord, manifest["facts"][0]["id"]).revoked = True
            assert (await client.get(endpoint)).status_code == 403

    asyncio.run(run())


def test_live_query_refreshes_current_business_window_before_analysis(seeded, monkeypatch):
    from datetime import date
    from commerce_hub.entrypoints.api.routers import operations

    c = Container(seeded.settings.model_copy(update={"operations_source_mode": "erp-readonly"}),
                  seeded.db, seeded.store)
    calls = []

    async def capture(container, scope, sid, start, end):
        calls.append((sid, start, end))

    monkeypatch.setattr(operations, "business_today", lambda: date(2026, 11, 17))
    monkeypatch.setattr(
        "commerce_hub.modules.integrations.adapters.teaching_erp.operations.capture_operations", capture
    )
    monkeypatch.setattr(operations, "request_for_operations", lambda *args: {"checked": True})
    monkeypatch.setattr(c.analyses, "create", lambda scope, req, key: {"analysisId": "fresh"})

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            login = await client.post("/auth/login", headers={"Origin": "http://127.0.0.1:8000"},
                                      json={"username": "support-a", "password": "synthetic-test-password"})
            headers = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": login.json()["csrfToken"],
                       "Idempotency-Key": "latest-operations"}
            body = {"storeId": "SA", "scenario": "SUPPLY_OPERATIONS", "question": "核查"}
            result = await client.post("/api/v1/operations/analyses", headers=headers, json=body)
            assert result.status_code == 202
            assert calls == [("SA", "2026-10-18", "2026-11-17")]
            calls.clear()
            assert (await client.post("/api/v1/operations/analyses", headers=headers,
                                      json={**body, "storeId": "SX"})).status_code == 403
            assert not calls
            from commerce_hub.foundation.errors import HubError

            async def failed(*args):
                raise HubError("ERP_NETWORK_ERROR", 502)

            monkeypatch.setattr(
                "commerce_hub.modules.integrations.adapters.teaching_erp.operations.capture_operations", failed
            )
            monkeypatch.setattr(c.analyses, "create", lambda *args: (_ for _ in ()).throw(
                AssertionError("failed refresh must never use an old analysis source")
            ))
            assert (await client.post("/api/v1/operations/analyses", headers=headers, json=body)).status_code == 502

    asyncio.run(run())
