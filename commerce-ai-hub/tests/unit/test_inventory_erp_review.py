import asyncio
from copy import deepcopy

from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import (
    InventoryClient,
    project_stock,
    summarize_sales,
    collect_inventory,
)
from tests.unit.test_operations_erp_adapter import profile


def test_short_nonfinal_page_cannot_skip_rows_and_report_complete():
    c = object.__new__(InventoryClient)

    async def get(path, q):
        n = 80 if q["offset"] == 0 else 5
        return dict(
            items=[{"id": q["offset"] + i} for i in range(n)], total=105, offset=q["offset"], limit=100
        )

    c._get = get
    rows, ok, reason = asyncio.run(c.read_all("products", {}, 10))
    assert not ok and len(rows) == 80 and reason == "SOURCE_SHORT_PAGE"


def test_missing_store_site_cannot_mix_same_named_different_sites():
    p = {"erpStoreId": 1, "localStoreId": "SA", "store_name": "Shared", "platform": "Amazon", "site": "美国"}
    shops = [
        {"id": 1, "tenant_id": 1, "store_name": "Shared", "platform": "Amazon", "site": "美国"},
        {"id": 3, "tenant_id": 1, "store_name": "Shared", "platform": "Amazon", "site": "UK"},
    ]
    base = {
        "tenant_id": 1,
        "store_name": "Shared",
        "platform": "Amazon",
        "order_time": "2026-09-01 10:00:00",
        "shipping_warehouse": "W",
        "fulfillment_status": "已发货",
        "item_list": [{"sku": "A", "quantity": 3}],
    }
    rows, unknown = summarize_sales(
        [{**base, "id": 1, "site": "UK"}, {**base, "id": 2, "site": "US"}, {**base, "id": 3}],
        p,
        1,
        {"W": "2"},
        "2026-09-01",
        "2026-09-30",
        True,
        shops=shops,
    )
    assert rows[0]["soldQty"] == "3" and rows[0]["coverage"] == "PARTIAL" and "A" in unknown


def test_target_store_id_conflicting_name_counts_as_normalization_loss():
    p = {"erpStoreId": 1, "localStoreId": "SA", "store_name": "one"}
    rows, loss = project_stock(
        [
            {
                "id": 1,
                "tenant_id": 1,
                "store_id": 1,
                "store_name": "WRONG",
                "sku": "A",
                "wid": 2,
                "quantity": 3,
                "available": 3,
            }
        ],
        p,
        1,
        {2: {"id": 2, "name": "W"}},
        "2026-11-13T00:00:00Z",
    )
    assert not rows and loss == 1


def test_store_scoped_catalog_does_not_copy_other_store_variants_or_contributors():
    p = profile()
    for sid, row in zip(("SA", "SB"), p["stores"]):
        row["localStoreId"] = sid
    wire = {"actorId": "DEMO_A", "tenantId": "DEMO_TA", "environment": "sandbox", "storeIds": ["SA", "SB"]}

    class Client:
        async def me(self):
            return {"id": 7, "scope": {"shops": [1, 2]}}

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
                n = int(q["store_id"])
                return (
                    [
                        {
                            "id": n,
                            "tenant_id": 1,
                            "store_id": n,
                            "wid": 2,
                            "warehouse_name": "W",
                            "sku": f"A{n}",
                            "quantity": 3,
                            "available": 3,
                        }
                    ],
                    True,
                    None,
                )
            if name == "products":
                return [{"id": q["sku"], "tenant_id": 1, "sku": q["sku"], "name": q["sku"]}], True, None
            return [], True, None

    values = asyncio.run(collect_inventory(Client(), p, wire, ["SA", "SB"], "2026-09-01", "2026-09-30"))
    for i, v in enumerate(values, 1):
        assert v["catalogScopeStoreIds"] == [v["storeIds"][0]]
        assert {r["sku"] for r in v["resources"]["products"]["records"]} == {f"A{i}"}


def test_aging_preserves_official_quantity_and_partial_balances_are_not_known():
    p = profile()
    p["stores"][0]["localStoreId"] = "SA"
    wire = {"actorId": "DEMO_A", "tenantId": "DEMO_TA", "environment": "sandbox", "storeIds": ["SA"]}
    raw = {
        "id": 1,
        "tenant_id": 1,
        "store_id": 1,
        "wid": 2,
        "warehouse_name": "W",
        "batch_no": "B",
        "sku": "A",
        "quantity": 3,
        "available": 3,
        "as_of": "2026-11-13T00:00:00Z",
    }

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
            ]

        async def read_all(self, name, q, max_pages):
            if name == "warehouses":
                return [{"id": 2, "tenant_id": 1, "name": "W"}], True, None
            if name == "inventory":
                return [deepcopy(raw)], True, None
            if name == "products":
                return [{"id": 1, "tenant_id": 1, "sku": "A", "name": "A", "unit": "piece"}], True, None
            if name == "inventory-aging":
                return [{**raw, "quantity": 9, "age_days": 20}], True, None
            if name == "stock/balances":
                return [{**raw, "defective": 1, "unavailable_other": 0}], False, "SOURCE_SHORT_PAGE"
            return [], True, None

    v = asyncio.run(collect_inventory(Client(), p, wire, ["SA"], "2026-09-01", "2026-09-30"))[0]
    assert v["resources"]["inventory"]["records"][0].get("unsellable") is None
    assert v["resources"]["inventory"]["records"][0]["unit"] == "piece"
    assert v["resources"]["batches"]["records"][0]["remainingQty"] == "9"
    assert v["resources"]["batches"]["records"][0]["asOf"] == "2026-11-13T00:00:00Z"


def test_collection_reserves_shared_budget_for_final_fresh_authorization():
    import time

    c = object.__new__(InventoryClient)
    c.calls = 350
    c.started = time.monotonic()

    async def get(path, q):
        raise AssertionError("must retain final authorization budget")

    c._get = get
    rows, ok, reason = asyncio.run(c.read_all("products", {}, 10))
    assert rows == [] and not ok and reason == "ERP_FINAL_AUTH_BUDGET_RESERVED"


def test_ambiguous_order_without_identifiable_sku_creates_global_sales_gap():
    p = {"erpStoreId": 1, "localStoreId": "SA", "store_name": "one"}
    good = {
        "id": 1,
        "tenant_id": 1,
        "store_id": 1,
        "order_time": "2026-09-01 10:00:00",
        "shipping_warehouse": "W",
        "fulfillment_status": "已发货",
        "item_list": [{"sku": "A", "quantity": 3}],
    }
    bad = {**good, "id": 2, "store_id": None, "item_list": [{}]}
    rows, unknown = summarize_sales([good, bad], p, 1, {"W": "2"}, "2026-09-01", "2026-09-30", True)
    assert "*" in unknown and rows[0]["coverage"] == "PARTIAL"


def test_conflicting_foreign_id_and_target_name_is_ambiguous_not_clean_exclusion():
    from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import resolve_store

    p = {"erpStoreId": 1, "localStoreId": "SA", "store_name": "one"}
    shops = [{"id": 1, "tenant_id": 1, "store_name": "one"}, {"id": 3, "tenant_id": 1, "store_name": "other"}]
    assert resolve_store({"tenant_id": 1, "store_id": 3, "store_name": "one"}, p, 1, shops) == "AMBIGUOUS"
