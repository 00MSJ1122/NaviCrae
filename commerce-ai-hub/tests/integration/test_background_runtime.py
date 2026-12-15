import asyncio
import threading
import time

from fastapi.testclient import TestClient

from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from tests.integration.test_operations_runtime import publish_demo


def test_api_manages_analysis_without_external_worker_and_stops_services(seeded):
    settings = seeded.settings.model_copy(update={"embedded_analysis_worker": True})
    c = Container(settings, seeded.db, seeded.store)
    publish_demo(c, seeded.scope)
    app = create_app(c)
    with TestClient(app, base_url=settings.allowed_origin) as client:
        login = client.post("/auth/login", json={"username": "support-a", "password": "synthetic-test-password"},
                            headers={"Origin": settings.allowed_origin})
        client.headers.update({"Origin": settings.allowed_origin, "X-CSRF-Token": login.json()["csrfToken"]})
        body = {"storeId": "SA", "scenario": "SUPPLY_OPERATIONS", "question": "核查当前业务记录中需要处理的问题"}
        aid = client.post("/api/v1/operations/snapshots", json=body,
                          headers={"Idempotency-Key": "managed-worker"}).json()["analysisId"]
        deadline = time.monotonic() + 20
        while client.get(f"/api/v1/operations/analyses/{aid}").json()["state"] in {"PENDING", "RUNNING"}:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        records = client.get(f"/api/v1/operations/analyses/{aid}/records")
        assert records.status_code == 200 and records.json()["items"]
        services = app.state.background_services
        assert len(services) == 2 and all(s.thread.is_alive() for s in services)
    assert all(not s.thread.is_alive() for s in services)


def test_slow_refresh_does_not_block_session_or_page_requests(seeded, monkeypatch):
    c = Container(seeded.settings, seeded.db, seeded.store)
    entered, release = threading.Event(), threading.Event()

    async def slow_refresh():
        entered.set()
        release.wait(5)  # A slow synchronous ERP/DB operation on the refresh event loop.
        await asyncio.Event().wait()

    monkeypatch.setattr(c.workspace_refresh, "serve", slow_refresh)
    app = create_app(c)
    try:
        with TestClient(app, base_url=c.settings.allowed_origin) as client:
            assert entered.wait(2)
            started = time.monotonic()
            login = client.post("/auth/login", json={"username": "support-a", "password": "synthetic-test-password"},
                                headers={"Origin": c.settings.allowed_origin})
            assert login.status_code == 200
            assert client.get("/auth/session").status_code == 200
            assert client.get("/login").status_code == 200
            assert time.monotonic() - started < 1.5
            release.set()
    finally:
        release.set()
    assert all(not s.thread.is_alive() for s in app.state.background_services)
