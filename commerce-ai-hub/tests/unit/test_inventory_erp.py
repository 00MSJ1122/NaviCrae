import asyncio
import json
from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import (
    InventoryClient,
    project_products,
    project_stock,
    summarize_sales,
)


def test_catalog_uses_explicit_style_color_size_and_keeps_unknown_variant():
    rows = project_products(
        [
            {
                "id": 1,
                "tenant_id": 1,
                "sku": "P-RED-M",
                "name": "T 红 M",
                "style": "P",
                "color": "红",
                "size": "M",
            },
            {"id": 2, "tenant_id": 1, "sku": "OTHER-BLUE-S", "name": "No attributes"},
        ],
        1,
    )
    assert rows[0]["productId"] == "P" and rows[0]["color"] == "红"
    assert rows[1]["color"] is None and rows[1]["size"] is None
    assert rows[1]["productId"] == "sku:OTHER-BLUE-S"


def test_stock_store_warehouse_scope_is_exact_and_never_fabricates_frozen():
    rows, loss = project_stock(
        [
            {
                "id": 1,
                "tenant_id": 1,
                "store_id": 1,
                "wid": 2,
                "warehouse_name": "W",
                "sku": "A",
                "quantity": 10,
                "available": 6,
            },
            {"id": 2, "tenant_id": 1, "store_id": 2, "wid": 2, "sku": "A", "quantity": 999, "available": 999},
        ],
        {"erpStoreId": 1, "localStoreId": "S", "store_name": "one"},
        1,
        {2: {"id": 2, "name": "W"}},
        "2026-11-13T12:00:00+08:00",
    )
    assert len(rows) == 1 and rows[0]["stock"] == "10" and rows[0]["storeId"] == "S"
    assert rows[0].get("frozen") is None
    assert loss == 0


def test_sales_summary_discards_pii_cancellations_and_never_uses_product_default_warehouse():
    p = {"erpStoreId": 1, "localStoreId": "S", "store_name": "one", "platform": "Amazon"}
    base = {
        "tenant_id": 1,
        "store_name": "one",
        "platform": "Amazon",
        "order_time": "2026-09-01 10:00:00",
        "fulfillment_status": "fulfilled",
        "shipping_warehouse": "W",
        "item_list": [{"sku": "A", "quantity": 3}],
        "buyer": "PRIVATE_BUYER",
        "phone": "PRIVATE_PHONE",
    }
    rows, unknown = summarize_sales(
        [
            {**base, "id": 1},
            {**base, "id": 2, "status_text": "已取消"},
            {**base, "id": 3, "shipping_warehouse": None},
        ],
        p,
        1,
        {"W": "2"},
        "2026-09-01",
        "2026-09-30",
        True,
    )
    assert rows[0]["soldQty"] == "3"
    assert "A" in unknown
    assert "PRIVATE" not in json.dumps(rows)


def test_full_pagination_includes_products_beyond_two_hundred():
    client = object.__new__(InventoryClient)

    async def get(path, query):
        offset = query["offset"]
        return {
            "items": [{"id": i} for i in range(offset, min(offset + 100, 208))],
            "total": 208,
            "offset": offset,
            "limit": 100,
        }

    client._get = get
    records, complete, reason = asyncio.run(client.read_all("products", {}, 10))
    assert complete and len(records) == 208 and reason is None


def test_owner_fact_pagination_reads_large_dataset_and_reports_a_real_limit():
    from types import SimpleNamespace

    client = object.__new__(InventoryClient)
    client.settings = SimpleNamespace(erp_connection_id="OWN_ERP_20261115")

    async def get(path, query):
        offset, limit = query["offset"], query["limit"]
        assert limit == 500
        return {"items": [{"id": i} for i in range(offset, min(offset + limit, 24653))],
                "total": 24653, "offset": offset, "limit": limit}

    client._get = get
    records, complete, reason = asyncio.run(client.read_all("agent-facts", {}, 120))
    assert complete and len(records) == 24653 and records[-1]["id"] == 24652 and reason is None
    records, complete, reason = asyncio.run(client.read_all("agent-facts", {}, 30))
    assert not complete and len(records) == 15000 and reason == "SOURCE_PAGE_LIMIT"


def test_actual_erp_fulfillment_vocabulary_counts_only_shipped_sales():
    p = {"erpStoreId": 1, "localStoreId": "S", "store_name": "one"}
    base = {
        "tenant_id": 1,
        "store_name": "one",
        "order_time": "2026-09-01 10:00:00",
        "shipping_warehouse": "W",
        "item_list": [{"sku": "A", "quantity": 3}],
    }
    rows, unknown = summarize_sales(
        [
            {**base, "id": 1, "fulfillment_status": "已发货"},
            {**base, "id": 2, "fulfillment_status": "Unshipped"},
            {**base, "id": 3, "fulfillment_status": "Cancelled"},
        ],
        p,
        1,
        {"W": "2"},
        "2026-09-01",
        "2026-09-30",
        True,
    )
    assert not unknown and rows[0]["soldQty"] == "3" and rows[0]["openDemandQty"] == "3"


def test_unapproved_new_shop_uses_only_exact_authorized_inventory_skus():
    from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import collect_inventory
    from tests.unit.test_operations_erp_adapter import profile

    p = profile()
    p["stores"][0]["localStoreId"] = "SA"
    p["stores"][1]["localStoreId"] = "SB"
    wire = {"actorId": "DEMO_A", "tenantId": "DEMO_TA", "environment": "sandbox", "storeIds": ["SA"]}

    class Client:
        async def me(self):
            return {"id": 7, "scope": {"shops": [1]}}

        async def page(self, name):
            return [
                {
                    "id": x["erpStoreId"],
                    "tenant_id": 1,
                    **{k: x[k] for k in ("platform", "store_name", "site")},
                }
                for x in p["stores"]
            ] + [{"id": 3, "tenant_id": 1}]

        async def read_all(self, name, q, max_pages):
            if name == "warehouses":
                return [{"id": 2, "tenant_id": 1, "name": "W"}], True, None
            if name == "inventory":
                return (
                    [
                        {
                            "id": 1,
                            "tenant_id": 1,
                            "store_id": 1,
                            "wid": 2,
                            "warehouse_name": "W",
                            "sku": "A",
                            "quantity": 3,
                            "available": 3,
                        }
                    ],
                    True,
                    None,
                )
            if name == "products":
                assert q.get("sku") == "A", "global catalog must not be read"
                return [{"id": 1, "tenant_id": 1, "sku": "A", "name": "A", "style": "P"}], True, None
            return [], True, None

    values = asyncio.run(collect_inventory(Client(), p, wire, ["SA"], "2026-09-01", "2026-09-30"))
    assert values[0]["catalogScopeMode"] == "STORE_SKUS"
    assert values[0]["catalogScopeStoreIds"] == ["SA"]
    assert values[0]["resources"]["products"]["coverage"] == "PARTIAL"
    assert {r["sku"] for r in values[0]["resources"]["products"]["records"]} == {"A"}
