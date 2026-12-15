"""归一六条不变量：逐条钉住，防止「看起来对」的回归。"""

from __future__ import annotations

from decimal import Decimal

import pytest
import httpx

from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
from commerce_hub.bootstrap.replenishment_settings import Settings

TOKEN = {"data": {"access_token": "tk", "expires_in": 7200}}


def _client(payload: dict) -> ErpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth" in request.url.path:
            return httpx.Response(200, json=TOKEN)
        return httpx.Response(200, json=payload)

    return ErpClient(
        Settings(
            APP_ENV="test",
            ERP_BASE_URL="https://erp.test/lingxing-erp",
            ERP_APP_ID="id",
            ERP_APP_SECRET="secret",
            ERP_TLS_VERIFY=True,
        ),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://erp.test"),
    )


async def test_available_is_taken_verbatim_not_recomputed():
    """不变量 1：available 直取，不再 quantity - reserved - frozen。"""
    rows = [
        {
            "sku": "SKT-AT-NV-M",
            "quantity": 100,
            "available": 55,
            "defective": 3,
            "unavailable_other": 5,
        }
    ]
    data = await _client({"items": rows, "total": 1}).balances("SKT-AT-NV-M")
    assert data["available"] == 55  # 不是 100-30-10


async def test_unsellable_is_defective_plus_unavailable_other():
    """不变量 2：unsellable = defective + unavailable_other，只解释不参与减法。"""
    rows = [
        {
            "sku": "SKT-AT-NV-M",
            "quantity": 100,
            "available": 55,
            "defective": 3,
            "unavailable_other": 5,
        }
    ]
    data = await _client({"items": rows, "total": 1}).balances("SKT-AT-NV-M")
    assert data["unsellable"] == 8
    assert data["available"] == 55


async def test_cross_warehouse_sum_is_order_independent():
    """不变量 6（合并顺序）：跨仓相加与行序无关。"""
    forward = [
        {"sku": "SKT-AT-NV-M", "warehouse_name": "华东服装仓", "quantity": 48, "available": 48},
        {"sku": "SKT-AT-NV-M", "warehouse_name": "美国FBA平台仓", "quantity": 18, "available": 18},
        {"sku": "SKT-AT-NV-M", "warehouse_name": "华东服装仓", "quantity": 0, "available": 0},
    ]
    backward = list(reversed(forward))
    first = await _client({"items": forward, "total": 3}).balances("SKT-AT-NV-M")
    second = await _client({"items": backward, "total": 3}).balances("SKT-AT-NV-M")
    assert first["available"] == second["available"] == 66
    assert first["stock"] == second["stock"] == 66


async def test_non_transit_statuses_are_not_counted():
    """不变量 3：只有待下单/待到货计在途。"""
    rows = [
        {
            "order_sn": "P1",
            "status_text": "待到货",
            "pending_qty": 72,
            "created_at": "2026-09-01T00:00:00+00:00",
            "item_list": [{"sku": "SKT-AT-NV-M", "quantity": 72}],
        },
        {
            "order_sn": "P2",
            "status_text": "待提交",
            "pending_qty": 100,
            "created_at": "2026-09-01T00:00:00+00:00",
            "item_list": [{"sku": "SKT-AT-NV-M", "quantity": 100}],
        },
        {
            "order_sn": "P3",
            "status_text": "已作废",
            "pending_qty": 50,
            "created_at": "2026-09-01T00:00:00+00:00",
            "item_list": [{"sku": "SKT-AT-NV-M", "quantity": 50}],
        },
        {
            "order_sn": "P4",
            "status_text": "已完成",
            "pending_qty": 30,
            "created_at": "2026-09-01T00:00:00+00:00",
            "item_list": [{"sku": "SKT-AT-NV-M", "quantity": 30}],
        },
    ]
    data = await _client({"items": rows, "total": 4}).open_purchases("SKT-AT-NV-M", as_of="2026-09-30")
    assert data["pending_qty"] == Decimal("72")


async def test_moq_and_pack_come_from_master_data():
    """不变量 4：moq/pack 取主档（无报价时就是主档值）。"""
    rows = [
        {
            "sku": "SKT-AT-NV-M",
            "moq": 48,
            "default_carton_qty": 24,
            "cost": 68.0,
            "procurement_lead_days": 14,
        }
    ]
    data = await _client({"items": rows, "total": 1}).products("SKT-AT-NV-M")
    assert data["moq"] == 48
    assert data["pack"] == 24
    assert data["unit_cost"] == Decimal("68.0")


pytestmark = pytest.mark.asyncio
