import asyncio
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from commerce_hub.contracts.erp_normalization import NormalizationReport
from commerce_hub.modules.integrations.adapters.erp_normalization import (
    NormalizationAudit,
    business_date,
    currency,
    identifier,
    integer,
    normalize_row,
    number,
    source_datetime,
    source_id,
    timestamp,
    unit,
)
from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import (
    collect_inventory,
    project_products,
    project_stock,
    summarize_sales,
)
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_orders
from tests.unit.test_operations_erp_adapter import profile


@pytest.mark.parametrize("raw,expected", [
    (12, "12"), (12.0, "12"), (Decimal("12.000"), "12"), (" 1,234.500 ", "1234.5"),
    ("1.2e3", "1200"), (0, "0"), ("0.00", "0"), ("-0.00", "0"),
    (None, None), ("", None), ("  ", None), ("12,34", None), ("1,23.4", None),
    ("1.234,50", None), ("$12", None), ("12件", None), (True, None), (False, None),
    (-1, None), ("NaN", None), (float("inf"), None), ("1e1000000", None), ("1e-1000000", None),
])
def test_precise_numbers_preserve_zero_and_reject_guesses(raw, expected):
    assert number(raw) == expected


def test_identifiers_currency_units_and_integer_days():
    assert identifier(" 001-AbC ") == "001-AbC"
    assert source_id("12") == 12
    assert source_id("0012") == "0012"
    assert source_id(True) is None
    assert integer("7.00") == 7
    assert integer("7.5") is None
    assert currency(" usd ") == "USD"
    assert currency(" rmb ") == "CNY"
    assert currency("$") is None
    assert unit(" PCS ") == "piece"
    assert unit("箱") == "carton"
    assert unit(None) is None


def test_times_require_known_zone_and_dates_keep_business_granularity():
    assert timestamp("2026/09/01 08:30:00+0800") == "2026-09-01T00:30:00Z"
    assert timestamp("2026-09-01 08:30:00", "Asia/Shanghai") == "2026-09-01T00:30:00Z"
    assert timestamp("2026-09-01 08:30:00") is None
    assert timestamp("2026-11-01 01:30:00", "America/New_York") is None
    assert timestamp("2026-03-08 02:30:00", "America/New_York") is None
    assert timestamp("2026-09-01") is None
    assert timestamp("2026-09-01 00:00:00", "Not/AZone") is None
    assert timestamp(0) is None
    assert source_datetime("2026/09/01 08:30:00") == "2026-09-01T08:30:00"
    assert business_date("2026/09/01") == "2026-09-01"
    assert business_date("09/01/2026") is None


def test_normalization_is_idempotent_and_audits_invalid_without_mutating_source():
    raw = {"id": "12", "sku": " 001-AbC ", "cost_currency": "$", "available": "",
           "quantity": "1,000.00", "inspected_qty": None,
           "item_list": [{"sku": " 001-AbC ", "quantity": "no quantity", "defective_qty": "0.00"}],
           "buyer": "PRIVATE_BUYER", "phone": "PRIVATE_PHONE"}
    original = deepcopy(raw)
    audit = NormalizationAudit()
    normalized = normalize_row("inventory", raw, audit)
    assert raw == original
    assert normalized == normalize_row("inventory", normalized)
    assert normalized["quantity"] == "1000"
    assert normalized["available"] is None
    assert normalized["item_list"][0]["quantity"] is None
    assert normalized["item_list"][0]["defective_qty"] == "0"
    report = NormalizationReport.model_validate(audit.report()).model_dump()
    assert report["missing"] == 2 and report["invalid"] == 2
    assert {item["sourceValue"] for item in report["issues"]} == {"$", "", None, "no quantity"}
    assert "PRIVATE" not in str(report)


def test_normalization_report_is_bounded_and_safe_for_nonfinite_inputs():
    audit = NormalizationAudit()
    for i in range(205):
        normalize_row("inventory", {"id": i, "available": float("nan")}, audit)
    report = audit.report()
    assert report["invalid"] == 205 and len(report["issues"]) == 200 and report["truncated"]
    NormalizationReport.model_validate(report).model_dump_json()


def test_published_format_errors_cannot_disclose_other_store_data():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import normalization_report

    audit = NormalizationAudit()
    p = profile()
    for sid, raw in [(1, "IN_SCOPE_ERROR"), (2, "PRIVATE_OTHER_SHOP"), (3, "PRIVATE_UNAUTHORIZED_SHOP")]:
        normalize_row("inventory", {"id": sid, "tenant_id": 1, "store_id": sid, "available": raw}, audit)
    client = SimpleNamespace(normalization=audit)
    own = normalization_report(client, p, p["stores"][0])
    assert own["invalid"] == 1 and own["issues"][0]["sourceValue"] == "IN_SCOPE_ERROR"
    assert "PRIVATE" not in str(own)


def test_blank_optional_fields_cannot_hide_malformed_values_or_other_store_samples():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import normalization_report

    p, audit = profile(), NormalizationAudit()
    for i in range(250):
        normalize_row("inventory", {"id": i, "tenant_id": 1, "store_id": 1, "quantity": None}, audit)
    normalize_row("inventory", {"id": 251, "tenant_id": 1, "store_id": 1, "quantity": "first bad"}, audit)
    normalize_row("inventory", {"id": 252, "tenant_id": 1, "store_id": 2, "quantity": "second bad"}, audit)
    client = SimpleNamespace(normalization=audit)
    own = normalization_report(client, p, p["stores"][0])
    other = normalization_report(client, p, p["stores"][1])
    assert own["issues"][0]["sourceValue"] == "first bad" and own["truncated"]
    assert other["issues"][0]["sourceValue"] == "second bad" and not other["truncated"]


def test_malformed_line_and_refund_containers_become_unknown_and_audited():
    audit = NormalizationAudit()
    value = normalize_row("sales-returns", {"id": 1, "item_list": ["broken", {"sku": "A", "quantity": "0"}],
                                              "refund_view": "broken"}, audit)
    assert value["item_list"] == [{}, {"sku": "A", "quantity": "0"}]
    assert value["refund_view"] is None
    assert audit.report()["invalid"] == 2


def test_all_business_projections_share_the_same_quantity_and_sku_format():
    p = {"erpStoreId": 1, "localStoreId": "ERP_S1", "store_name": "shop"}
    products = project_products([{"id": "1", "tenant_id": "1", "sku": " 001-AbC ",
                                  "cost": "1,234.500", "default_carton_qty": "12.00",
                                  "cost_currency": " cny ", "unit": "件"}], 1)
    assert products[0]["sku"] == "001-AbC"
    assert products[0]["pack"] == "12" and products[0]["unitCost"] == "1234.5"
    assert products[0]["unit"] == "piece" and products[0]["currency"] == "CNY"
    stocks, loss = project_stock([
        {"id": "1", "tenant_id": "1", "store_id": "1", "wid": "2", "sku": " 001-AbC ",
         "quantity": "1,200.00", "available": "0.00"},
        {"id": 2, "tenant_id": 1, "store_id": 1, "wid": 2, "sku": "missing", "quantity": "bad"},
    ], p, 1, {2: {"id": 2, "name": "W"}}, "2026-11-14T00:00:00Z")
    assert not loss
    assert stocks[0]["stock"] == "1200" and stocks[0]["available"] == "0"
    assert stocks[1]["stock"] is None and stocks[1]["available"] is None
    orders = [{"id": "3", "tenant_id": "1", "store_id": "1", "fulfillment_status": " SHIPPED ",
               "order_time": "2026/09/01 10:00:00", "shipping_warehouse": " W ",
               "item_list": [{"sku": " 001-AbC ", "quantity": "1,200.00"}]}]
    summary, unknown = summarize_sales(orders, p, 1, {"W": "2"}, "2026-09-01", "2026-09-30", True)
    assert not unknown and summary[0]["soldQty"] == "1200"
    mapped = project_orders(orders, p, 1)
    assert mapped[0]["status"] == "SHIPPED" and mapped[0]["quantity"] == "1200"


def test_aggregated_quantities_also_use_canonical_decimal_format():
    p = {"erpStoreId": 1, "localStoreId": "ERP_S1", "store_name": "shop"}
    base = {"tenant_id": 1, "store_id": 1, "fulfillment_status": "shipped",
            "order_time": "2026-09-01T08:00:00+08:00", "shipping_warehouse": "W"}
    rows = [{**base, "id": i, "item_list": [{"sku": "A", "quantity": n}]}
            for i, n in enumerate(("1.2", "1.8"), 1)]
    result, unknown = summarize_sales(rows, p, 1, {"W": "2"}, "2026-09-01", "2026-09-30", True)
    assert not unknown and result[0]["soldQty"] == "3"


@pytest.mark.asyncio
async def test_read_clients_normalize_actual_responses_before_pagination():
    from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import InventoryClient
    from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
    from tests.integration.test_erp_client import erp_settings
    from tests.replenishment.test_erp_client import _settings

    def send(req):
        if req.url.path.endswith("access-token"):
            return httpx.Response(200, json={"code": 0, "data": {"access_token": "synthetic", "refresh_token": "r"}})
        return httpx.Response(200, json={"items": [
            {"id": "1", "tenant_id": "1", "sku": " 001-AbC ", "quantity": "1,000.00", "available": "0.00"}
        ], "total": 1, "offset": 0, "limit": 100})

    async with InventoryClient(erp_settings(), transport=httpx.MockTransport(send)) as client:
        rows, complete, reason = await client.read_all("inventory", {})
        assert complete and reason is None
        assert rows[0]["id"] == 1 and rows[0]["sku"] == "001-AbC"
        assert rows[0]["quantity"] == "1000" and rows[0]["available"] == "0"
        assert client.normalization.report()["converted"] > 0
    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
        client = ErpClient(_settings(), http=http)
        balances = await client.balances("001-AbC")
        assert balances["stock"] == 1000 and balances["available"] == 0


def test_duplicate_database_ids_cannot_hide_behind_string_vs_integer_formats():
    from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import InventoryClient

    client = object.__new__(InventoryClient)

    async def get(*args):
        return {"items": [{"id": 1}, {"id": "1"}], "total": 2}

    client._get = get
    rows, complete, reason = asyncio.run(client.read_all("products", {}))
    assert len(rows) == 1 and not complete and reason == "SOURCE_PAGE_DUPLICATE"


@pytest.mark.asyncio
async def test_quality_and_missing_board_values_use_common_format():
    from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient

    async def get_rows(*args):
        return [{"sku": " 001-AbC ", "inspected_qty": "1,000.00", "defective_qty": "0.00"}], False

    result = await ErpClient.inbound_quality(SimpleNamespace(_get_all_capped=get_rows), "001-AbC")
    assert result["inspected"] == 1000 and result["defective"] == 0


@pytest.mark.asyncio
async def test_unknown_purchase_status_or_creation_timezone_cannot_prove_zero_supply():
    from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient

    rows = [{"sku": "001-AbC", "status_text": "unexpected", "pending_qty": "0"}]

    async def get_rows(*args):
        return rows, False

    client = SimpleNamespace(_get_all_capped=get_rows)
    result = await ErpClient.open_purchases(client, "001-AbC", "2026-09-30")
    assert result["pending_qty"] is None
    rows[0].update(status_text="待到货", created_at="2026-09-01 10:00:00")
    result = await ErpClient.open_purchases(client, "001-AbC", "2026-09-30", "2026-09-30T23:59:59Z")
    assert result["pending_qty"] is None


def test_collection_keeps_unknown_inputs_available_for_manual_completion():
    p = profile()
    p["stores"][0]["localStoreId"] = "SA"
    wire = {"actorId": "DEMO_A", "tenantId": "DEMO_TA", "environment": "sandbox", "storeIds": ["SA"]}

    class Client:
        async def me(self):
            return {"id": 7, "scope": {"shops": [1]}}

        async def page(self, name):
            return [{"id": "1", "tenant_id": "1", **{k: p["stores"][0][k] for k in ("platform", "store_name", "site")}}]

        async def read_all(self, name, *args):
            if name == "warehouses":
                return [{"id": "2", "tenant_id": "1", "name": " W "}], True, None
            if name == "inventory":
                return [{"id": "1", "tenant_id": "1", "store_id": "1", "wid": "2", "warehouse_name": " W ",
                         "sku": " 001-AbC ", "quantity": "0.00", "available": "", "as_of": "2026-11-14T08:00:00+08:00"}], True, None
            if name == "products":
                return [{"id": "1", "tenant_id": "1", "sku": " 001-AbC ", "cost": "bad", "cost_currency": "$"}], True, None
            return [], True, None

    bundle = asyncio.run(collect_inventory(Client(), p, wire, ["SA"], "2026-09-01", "2026-09-30"))[0]
    stock = bundle["resources"]["inventory"]["records"][0]
    product = bundle["resources"]["products"]["records"][0]
    assert stock["stock"] == "0" and stock["available"] is None
    assert stock["sku"] == "001-AbC" and stock["asOf"] == "2026-11-14T00:00:00Z"
    assert product["pack"] is None and product["unitCost"] is None and product["currency"] is None
