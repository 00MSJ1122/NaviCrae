"""T6b ERP 读客户端：token 复用、翻页、归一不变量、错误映射（全部离线）。"""

import httpx
import pytest

from commerce_hub.contracts.common import ErrorCode
from commerce_hub.foundation.replenishment_errors import DomainGap, ErpConflict, ErpError
from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
from commerce_hub.bootstrap.replenishment_settings import Settings


def _settings(**over) -> Settings:
    base = {
        "ERP_LIVE": True,
        "ERP_APP_ID": "admin",
        "ERP_APP_SECRET": "admin",
        "ERP_PAGE_LIMIT": 2,
        "ERP_TLS_VERIFY": True,
    }
    base.update(over)
    return Settings(_env_file=None, **base)


class Recorder:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.handler = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)

    @property
    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def _client(handler, recorder=None, settings=None) -> ErpClient:
    transport = httpx.MockTransport(recorder or handler)
    http = httpx.AsyncClient(transport=transport, base_url="https://erp.test")
    return ErpClient(settings or _settings(), http=http)


def _auth_ok() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "code": 0,
            "data": {
                "access_token": "access.test",
                "refresh_token": "refresh.test",
                "expires_in": 7200,
            },
        },
    )


async def test_token_is_cached_across_calls():
    rec = Recorder()
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            calls["n"] += 1
            return _auth_ok()
        return httpx.Response(200, json={"items": [], "total": 0})

    rec.handler = handler
    client = _client(handler, recorder=rec)
    await client.get("/api/v1/products")
    await client.get("/api/v1/products")
    assert calls["n"] == 1
    assert rec.requests[-1].headers["authorization"] == "Bearer access.test"


async def test_401_forces_single_reauth_then_succeeds():
    state = {"auth": 0, "hits": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            state["auth"] += 1
            return _auth_ok()
        state["hits"] += 1
        if state["hits"] == 1:
            return httpx.Response(401, json={"message": "token expired"})
        return httpx.Response(200, json={"items": [], "total": 0})

    client = _client(handler)
    payload = await client.get("/api/v1/products")
    assert payload["total"] == 0
    assert state["auth"] == 2


async def test_pagination_walks_until_total():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        offset = int(request.url.params.get("offset", "0"))
        items = [{"sku": f"S{offset + 1}"}, {"sku": f"S{offset + 2}"}]
        return httpx.Response(200, json={"items": items, "total": 3, "limit": 2, "offset": offset})

    client = _client(handler)
    rows = await client.get_all("/api/v1/products")
    assert [r["sku"] for r in rows] == ["S1", "S2", "S3"]


async def test_balances_use_erp_available_directly():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "sku": "SKT-AT-NV-M",
                        "quantity": 48,
                        "available": 48,
                        "defective": 0,
                        "unavailable_other": 0,
                    },
                    {
                        "sku": "SKT-AT-NV-M",
                        "quantity": 18,
                        "available": 18,
                        "defective": 0,
                        "unavailable_other": 0,
                    },
                ],
                "total": 2,
            },
        )

    client = _client(handler)
    buckets = await client.balances("SKT-AT-NV-M")
    assert buckets["available"] == 66
    assert buckets["stock"] == 66
    assert buckets["unsellable"] == 0


async def test_balances_reject_available_greater_than_quantity():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "sku": "X",
                        "quantity": 10,
                        "available": 12,
                        "defective": 0,
                        "unavailable_other": 0,
                    }
                ],
                "total": 1,
            },
        )

    client = _client(handler)
    with pytest.raises(DomainGap) as exc:
        await client.balances("X")
    assert exc.value.code is ErrorCode.INVALID_INVENTORY


async def test_open_purchases_counts_only_transit_statuses():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(
            200,
            json={
                "items": [
                    {"sku": "SKT-AT-NV-M", "status_text": "待到货", "pending_qty": 240, "planned_arrival": "2026-11-20"},
                    {"sku": "SKT-AT-NV-M", "status_text": "待下单", "pending_qty": 60, "planned_arrival": "2026-11-18"},
                    {"sku": "SKT-AT-NV-M", "status_text": "待审核", "pending_qty": 999, "planned_arrival": "2026-11-10"},
                    {"sku": "SKT-AT-NV-M", "status_text": "已完成", "pending_qty": 500, "planned_arrival": None},
                    {"sku": "SKT-AT-NV-M", "status_text": "待提交", "pending_qty": 77, "planned_arrival": None},
                ],
                "total": 5,
            },
        )

    client = _client(handler, settings=_settings(ERP_PAGE_LIMIT=200))
    result = await client.open_purchases("SKT-AT-NV-M")
    assert result["pending_qty"] == 300
    assert result["arrivals"] == ["2026-11-18", "2026-11-20"]


async def test_snapshot_conflict_degrades_instead_of_failing():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        if request.method == "POST":
            return httpx.Response(409, json={"message": "已有导出快照"})
        return httpx.Response(200, json={"items": [{"sku": "A"}], "total": 1})

    client = _client(handler)
    snapshot = await client.try_snapshot()
    assert snapshot is None
    assert client.snapshot_mode == "DEGRADED"


async def test_server_busy_maps_to_erp_busy():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(503, json={"message": "database is locked"})

    client = _client(handler)
    with pytest.raises(ErpError) as exc:
        await client.get("/api/v1/products")
    assert exc.value.code == "ERP_BUSY"


async def test_conflict_is_raised_as_erp_conflict():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(409, json={"message": "UNIQUE constraint failed"})

    client = _client(handler)
    with pytest.raises(ErpConflict) as exc:
        await client.post("/api/v1/purchase-orders", json={"order_sn": "X"})
    assert "UNIQUE" in exc.value.message


async def test_products_normalizes_purchase_policy():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "sku": "SKT-AT-NV-M",
                        "moq": 48,
                        "default_carton_qty": 24,
                        "procurement_lead_days": 14,
                        "cost": 68.0,
                        "supplier_name": "杭州青缇针织有限公司",
                    }
                ],
                "total": 1,
            },
        )

    client = _client(handler)
    policy = await client.products("SKT-AT-NV-M")
    assert policy["moq"] == 48
    assert policy["pack"] == 24
    assert policy["lead_days"] == 14
    assert policy["unit_cost"] == 68
    assert policy["supplier_name"] == "杭州青缇针织有限公司"


async def test_inbound_quality_sums_inspected_and_defective():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(
            200,
            json={
                "items": [
                    {"sku": "SKT-AT-NV-M", "inspected_qty": 100, "defective_qty": 4, "qc_status": "合格"},
                    {"sku": "SKT-AT-NV-M", "inspected_qty": 100, "defective_qty": 6, "qc_status": "不合格"},
                ],
                "total": 2,
            },
        )

    client = _client(handler)
    stat = await client.inbound_quality("SKT-AT-NV-M")
    assert stat["inspected"] == 200
    assert stat["defective"] == 10


async def test_replenishment_returns_daily_sales_and_platform_advice():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "sku": "SKT-AT-NV-M",
                        "daily_sales": 10.0,
                        "safety_days": 7,
                        "lead_days": 30,
                        "moq": 20,
                        "suggested_qty": 60,
                        "recommendation_no": "SKT-AT-NV-M-20261005-4921",
                        "status_text": "已生成采购单",
                    }
                ],
                "total": 1,
            },
        )

    client = _client(handler)
    advice = await client.replenishment("SKT-AT-NV-M")
    assert advice["daily_sales"] == 10
    assert advice["safety_days"] == 7
    assert advice["suggested_qty"] == 60
    assert advice["recommendation_no"] == "SKT-AT-NV-M-20261005-4921"


async def test_product_and_plan_queries_never_use_another_skus_partial_match():
    from commerce_hub.foundation.replenishment_errors import AppError

    def handler(request):
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(200, json={"items": [{"sku": "SKU-OTHER", "id": 999}], "total": 1})

    client = _client(handler)
    with pytest.raises(AppError):
        await client.products("SKU")
    assert await client.replenishment("SKU") == {}


async def test_missing_daily_sales_and_pending_quantity_are_never_zeroed():
    def handler(request):
        if request.url.path.endswith("/oauth/access-token"):
            return _auth_ok()
        return httpx.Response(200, json={
            "items": [{"sku": "X", "status_text": "待到货", "pending_qty": None, "daily_sales": None}],
            "total": 1,
        })

    client = _client(handler)
    assert (await client.replenishment("X"))["daily_sales"] is None
    assert (await client.open_purchases("X"))["pending_qty"] is None


async def test_truncated_purchase_scan_requires_manual_supply():
    client = _client(lambda _: _auth_ok())

    async def truncated(*args):
        return [{"sku": "X", "status_text": "待到货", "pending_qty": 20}], True

    client._get_all_capped = truncated
    assert (await client.open_purchases("X"))["pending_qty"] is None


pytestmark = pytest.mark.asyncio
