"""T6b 补强：ERP 服务端不认 sku 过滤，必须在客户端兜底筛。"""

from __future__ import annotations

import pytest
import httpx

from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
from commerce_hub.bootstrap.replenishment_settings import Settings

TOKEN = {"data": {"access_token": "tk", "expires_in": 7200}}


def _settings() -> Settings:
    return Settings(
        APP_ENV="test",
        ERP_BASE_URL="https://erp.test/lingxing-erp",
        ERP_APP_ID="id",
        ERP_APP_SECRET="secret",
        ERP_TLS_VERIFY=True,
    )


def _client(handler) -> ErpClient:
    return ErpClient(
        _settings(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://erp.test"),
    )


def _routed(pages: list[dict], seen: list[httpx.URL] | None = None):
    state = {"page": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth" in request.url.path:
            return httpx.Response(200, json=TOKEN)
        if seen is not None:
            seen.append(request.url)
        index = min(state["page"], len(pages) - 1)
        page = pages[index]
        state["page"] += 1
        return httpx.Response(200, json=page)

    return handler


async def test_balances_sums_only_the_requested_sku():
    rows = [
        {"sku": "SKT-AT-NV-M", "warehouse_name": "美国FBA平台仓", "quantity": 18, "available": 18},
        {"sku": "SKT-AT-NV-M", "warehouse_name": "华东服装仓", "quantity": 48, "available": 48},
        {"sku": "HOD-AT-IV-L", "warehouse_name": "华东服装仓", "quantity": 72, "available": 72},
    ]
    client = _client(_routed([{"items": rows, "total": 3}]))
    data = await client.balances("SKT-AT-NV-M")
    assert data["available"] == 66
    assert data["stock"] == 66
    assert data["rows"] == 2


async def test_products_picks_the_matching_row_not_the_first():
    rows = [
        {"sku": "OTHER-SKU", "moq": 1, "cost": 1, "default_carton_qty": 1},
        {
            "sku": "SKT-AT-NV-M",
            "moq": 48,
            "cost": 68.0,
            "default_carton_qty": 24,
            "procurement_lead_days": 14,
            "supplier_name": "杭州青缇针织有限公司",
        },
    ]
    client = _client(_routed([{"items": rows, "total": 2}]))
    data = await client.products("SKT-AT-NV-M")
    assert data["moq"] == 48
    assert data["pack"] == 24
    assert data["lead_days"] == 14
    assert data["unit_cost"] == 68


async def test_inbound_quality_aggregates_only_matching_item_lines():
    rows = [
        {
            "order_sn": "IB-1",
            "status_text": "已入库",
            "item_list": [{"sku": "SKT-AT-NV-M", "inspected_qty": 100, "defective_qty": 4}],
        },
        {
            "order_sn": "IB-2",
            "status_text": "已入库",
            "item_list": [{"sku": "SKT-AT-NV-M", "inspected_qty": 50, "defective_qty": 1}],
        },
        {
            "order_sn": "IB-3",
            "status_text": "已入库",
            "item_list": [{"sku": "HOD-AT-IV-L", "inspected_qty": 999, "defective_qty": 999}],
        },
    ]
    client = _client(_routed([{"items": rows, "total": 3}]))
    data = await client.inbound_quality("SKT-AT-NV-M", as_of="2026-09-30")
    assert data["inspected"] == 150
    assert data["defective"] == 5
    assert data["truncated"] is False


async def test_inbound_quality_passes_the_90_day_window():
    seen: list[httpx.URL] = []
    client = _client(_routed([{"items": [], "total": 0}], seen))
    await client.inbound_quality("SKT-AT-NV-M", as_of="2026-09-30")

    query = dict(seen[-1].params)
    assert query["date_to"] == "2026-09-30"
    assert query["date_from"] == "2026-07-02"
    assert "sku" not in query  # 服务端不认，别再传


async def test_open_purchases_drops_orders_created_after_as_of():
    rows = [
        {
            "order_sn": "PO-BASE",
            "status_text": "待到货",
            "created_at": "2026-09-23T09:00:00+00:00",
            "pending_qty": 72,
            "planned_arrival": "2026-10-08 09:00:00",
            "item_list": [{"sku": "SKT-AT-NV-M", "quantity": 72}],
        },
        {
            "order_sn": "PO-AGENT-LATE",
            "status_text": "待到货",
            "created_at": "2026-10-05T11:49:36+00:00",
            "pending_qty": 144,
            "planned_arrival": "2026-10-14 09:00:00",
            "item_list": [{"sku": "SKT-AT-NV-M", "quantity": 144}],
        },
    ]
    client = _client(_routed([{"items": rows, "total": 2}]))
    data = await client.open_purchases(
        "SKT-AT-NV-M", as_of="2026-09-30", created_before="2026-09-30T23:59:59+00:00"
    )
    assert data["pending_qty"] == 72
    assert data["arrivals"] == ["2026-10-08T09:00:00"]


async def test_inbound_quality_gives_up_instead_of_scanning_forever():
    page = {
        "items": [{"order_sn": "IB-X", "item_list": [{"sku": "OTHER", "inspected_qty": 1}]}] * 200,
        "total": 90353,
    }
    client = _client(_routed([page]))
    data = await client.inbound_quality("SKT-AT-NV-M", as_of="2026-09-30")
    assert data["inspected"] is None
    assert data["truncated"] is True


pytestmark = pytest.mark.asyncio
