import asyncio
import httpx
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app


def test_inventory_query_auth_scope_and_combination_filters(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            assert (await client.get("/api/v1/replenishment/inventory/config")).status_code == 401
            login = await client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"username": "support-a", "password": "synthetic-test-password"},
            )
            headers = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": login.json()["csrfToken"]}
            body = {"dateFrom": "2026-09-01", "dateTo": "2026-09-30", "storeIds": ["SX"]}
            denied = await client.post("/api/v1/replenishment/inventory/query", headers=headers, json=body)
            assert denied.status_code == 403
            body["storeIds"] = ["SA"]
            response = await client.post("/api/v1/replenishment/inventory/query", headers=headers, json=body)
            assert response.status_code == 200, response.text
            report = response.json()
            assert report["rows"] and all(r["storeId"] == "SA" for r in report["rows"])
            assert report["source"]["businessWrites"] == 0 and report["source"]["modelCalls"] == 0
            item = next(
                r for r in report["rows"] if r.get("color") and r.get("size") and r.get("warehouseId")
            )
            body.update(
                productIds=[item["productId"]],
                colors=[item["color"]],
                sizes=[item["size"]],
                warehouseIds=[item["warehouseId"]],
            )
            filtered = (
                await client.post("/api/v1/replenishment/inventory/query", headers=headers, json=body)
            ).json()
            assert filtered["rows"]
            assert all(
                r["productId"] == item["productId"]
                and r["color"] == item["color"]
                and r["size"] == item["size"]
                and r["warehouseId"] == item["warehouseId"]
                for r in filtered["rows"]
            )

    asyncio.run(run())


def erp_snapshot(seeded, monkeypatch):
    from commerce_hub.contracts.identity import AuthorizedScope
    from commerce_hub.infrastructure.mysql import Actor
    from commerce_hub.foundation.clock import digest
    from commerce_hub.modules.integrations.inventory import fixture_bundle, publish_inventory
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations

    with seeded.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.store_ids = ["SA", "SB"]
        actor.auth_epoch += 1
        scope = AuthorizedScope(
            actor.id, actor.tenant_id, actor.environment, tuple(actor.store_ids), actor.auth_epoch
        )
    profile = {
        "approvedBy": "USER_2026-11-13",
        "actorId": scope.actor_id,
        "tenantId": scope.tenant_id,
        "environment": scope.environment,
        "sourceActorId": 7,
        "sourceTenantId": 1,
        "stores": [
            {"localStoreId": "SA", "erpStoreId": 1, "platform": "Amazon", "store_name": "one", "site": "US"},
            {"localStoreId": "SB", "erpStoreId": 2, "platform": "Shopify", "store_name": "two", "site": "US"},
        ],
    }
    monkeypatch.setattr(operations, "load_operations_profile", lambda: profile)
    allowed = [1, 2]

    class Client:
        def __init__(self, settings):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def me(self):
            return {"id": 7, "scope": {"shops": list(allowed)}}

        async def page(self, name):
            return [
                {
                    "id": p["erpStoreId"],
                    "tenant_id": 1,
                    **{k: p[k] for k in ("platform", "store_name", "site")},
                }
                for p in profile["stores"]
            ]

    monkeypatch.setattr(operations, "OperationsClient", Client)
    c = Container(
        seeded.settings.model_copy(update={"operations_source_mode": "erp-readonly"}), seeded.db, seeded.store
    )
    b = fixture_bundle(scope, ["SA"])
    b.update(
        sourceMode="erp-readonly",
        datasetKind="SYNTHETIC_TEACHING",
        mappingHash=digest(profile),
        catalogScopeStoreIds=["SA", "SB"],
    )
    ref = publish_inventory(c, scope, b)
    return c, scope, b, ref, allowed


def test_inventory_shared_catalog_revocation_denies_disclosure(seeded, monkeypatch):
    import pytest
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.modules.integrations.inventory import verify_inventory_origin

    c, scope, b, ref, allowed = erp_snapshot(seeded, monkeypatch)
    asyncio.run(verify_inventory_origin(c, scope, [b]))
    allowed.remove(2)
    with pytest.raises(HubError, match="ERP_SCOPE_UNKNOWN"):
        asyncio.run(verify_inventory_origin(c, scope, [b]))


def test_single_captured_store_evidence_does_not_require_other_store_snapshot(seeded, monkeypatch):
    c, scope, b, ref, allowed = erp_snapshot(seeded, monkeypatch)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(c)), base_url="http://127.0.0.1:8000"
        ) as client:
            await client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1:8000"},
                json={"username": "support-a", "password": "synthetic-test-password"},
            )
            response = await client.get(ref["url"])
            assert response.status_code == 200, response.text
            assert response.json()["storeIds"] == ["SA"]

    asyncio.run(run())


def test_new_unapproved_source_shop_blocks_shared_catalog_disclosure(seeded, monkeypatch):
    import pytest
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.modules.integrations.inventory import verify_inventory_origin
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations

    c, scope, b, ref, allowed = erp_snapshot(seeded, monkeypatch)
    old = operations.OperationsClient.page

    async def listing(self, name):
        return await old(self, name) + [
            {"id": 3, "tenant_id": 1, "platform": "Amazon", "store_name": "new-shop", "site": "US"}
        ]

    monkeypatch.setattr(operations.OperationsClient, "page", listing)
    with pytest.raises(HubError, match="INVENTORY_CATALOG_SCOPE_DENIED"):
        asyncio.run(verify_inventory_origin(c, scope, [b]))


def test_config_keeps_available_store_and_reports_missing_store(seeded, monkeypatch):
    from commerce_hub.entrypoints.api.routers.inventory import configuration

    c, scope, b, ref, allowed = erp_snapshot(seeded, monkeypatch)
    cfg = asyncio.run(configuration(c, scope))
    assert cfg["captureRequiredStoreIds"] == ["SB"]
    assert cfg["options"]["skus"] and cfg["snapshots"][0]["storeId"] == "SA"


def test_config_recovers_from_old_global_catalog_after_new_shop_appears(seeded, monkeypatch):
    from commerce_hub.entrypoints.api.routers.inventory import configuration
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations

    c, scope, b, ref, allowed = erp_snapshot(seeded, monkeypatch)
    old = operations.OperationsClient.page

    async def listing(self, name):
        return await old(self, name) + [{"id": 3, "tenant_id": 1}]

    monkeypatch.setattr(operations.OperationsClient, "page", listing)
    cfg = asyncio.run(configuration(c, scope))
    assert cfg["captureRequiredStoreIds"] == ["SA", "SB"]
    assert cfg["options"]["skus"] == [] and cfg.get("snapshots", []) == []
    assert any("INVENTORY_CATALOG_SCOPE_DENIED" in s for s in cfg["notices"])


def test_capture_final_verification_reuses_client_and_counts_real_requests(seeded, monkeypatch):
    from commerce_hub.modules.integrations.inventory import verify_inventory_origin

    c, scope, b, ref, allowed = erp_snapshot(seeded, monkeypatch)
    events = []

    class SharedClient:
        calls = 17

        async def _authenticate(self):
            self.calls += 1
            events.append("auth")

        async def me(self):
            self.calls += 1
            events.append("me")
            return {"id": 7, "scope": {"shops": [1, 2]}}

        async def page(self, name):
            self.calls += 1
            events.append("shops")
            from commerce_hub.modules.integrations.adapters.teaching_erp.operations import (
                load_operations_profile,
            )

            return [
                {
                    "id": p["erpStoreId"],
                    "tenant_id": 1,
                    **{k: p[k] for k in ("platform", "store_name", "site")},
                }
                for p in load_operations_profile()["stores"]
            ]

    shared = SharedClient()
    asyncio.run(verify_inventory_origin(c, scope, [b], client=shared))
    assert shared.calls == 20 and events == ["auth", "me", "shops"]
