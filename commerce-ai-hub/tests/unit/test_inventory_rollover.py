import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import (
    collect_inventory, maintained_sales_window,
)
from tests.unit.test_operations_erp_adapter import profile

OLD = ("2026-10-19", "2026-11-18")
NEW = ("2026-10-20", "2026-11-19")


def sources(window=OLD):
    chosen = [{"erpStoreId": 1, "localStoreId": "S1"}, {"erpStoreId": 2, "localStoreId": "S2"}]
    stock = {sid: [{"sku": "A", "warehouseId": "7"}] for sid in ("S1", "S2")}
    facts = [{"id": n, "kind": "sales", "store_id": n, "warehouse_id": 7, "sku": "A",
              "period_start": window[0], "period_end": window[1], "sold_qty": 31, "open_demand_qty": 0}
             for n in (1, 2)]
    return facts, stock, chosen


def test_automatic_window_keeps_last_fully_maintained_period_after_midnight():
    facts, stock, chosen = sources()
    assert maintained_sales_window(facts, stock, chosen, *NEW) == OLD
    current, _, _ = sources(NEW)
    assert maintained_sales_window(facts + current, stock, chosen, *NEW) == NEW


@pytest.mark.parametrize("change", ["missing_store", "missing_quantity", "duplicate", "negative", "invalid_date", "future", "missing_warehouse"])
def test_incomplete_or_invalid_facts_cannot_be_selected_as_a_maintained_period(change):
    facts, stock, chosen = sources()
    if change == "missing_store":
        facts.pop()
    elif change == "missing_quantity":
        facts[0]["sold_qty"] = None
    elif change == "duplicate":
        facts.append(deepcopy(facts[0]))
    elif change == "negative":
        facts[0]["sold_qty"] = -1
    elif change == "invalid_date":
        facts[0]["period_start"] = "invalid"
    elif change == "future":
        for row in facts:
            row["period_end"] = "2026-12-01"
    else:
        stock["S1"].append({"sku": "A", "warehouseId": "8"})
    assert maintained_sales_window(facts, stock, chosen, *NEW) == NEW


def test_window_selection_ignores_facts_outside_authorized_store_warehouse_and_sku():
    facts, stock, chosen = sources()
    extra = {**facts[0], "store_id": 99, "period_end": NEW[1]}
    assert maintained_sales_window(facts + [extra], stock, chosen, *NEW) == OLD
    stock["S2"] = []
    assert maintained_sales_window(facts, stock, chosen, *NEW) == NEW


class OwnerClient:
    settings = SimpleNamespace(erp_connection_id="OWN_ERP_20261115")

    def __init__(self, incomplete=False):
        self.queries = []
        self.incomplete = incomplete
        self.profile = profile()

    async def me(self):
        return {"id": 7, "scope": {"shops": [1, 2]}}

    async def page(self, name):
        return [{"id": p["erpStoreId"], "tenant_id": 1,
                 **{k: p[k] for k in ("platform", "store_name", "site")}} for p in self.profile["stores"]]

    async def read_all(self, name, query, max_pages):
        self.queries.append((name, query))
        if name == "warehouses":
            return [{"id": 7, "tenant_id": 1, "name": "W"}], True, None
        if name == "inventory":
            sid = int(query["store_id"])
            return [{"id": sid, "tenant_id": 1, "store_id": sid, "wid": 7, "warehouse_name": "W",
                     "sku": "A", "quantity": 14, "available": 14}], True, None
        if name == "products":
            return [{"id": 1, "tenant_id": 1, "sku": "A", "name": "A", "unit": "piece"}], True, None
        if name == "agent-facts":
            return sources()[0], not self.incomplete, None
        return [], True, None


@pytest.mark.parametrize("automatic,incomplete,expected", [(True, False, OLD), (False, False, NEW), (True, True, NEW)])
def test_collection_retains_latest_stock_but_only_auto_refresh_can_select_maintained_sales(automatic, incomplete, expected):
    client = OwnerClient(incomplete)
    p = client.profile
    wire = {"actorId": "DEMO_A", "tenantId": "DEMO_TA", "environment": "sandbox", "storeIds": ["ERP_S1", "ERP_S2"]}
    values = asyncio.run(collect_inventory(client, p, wire, wire["storeIds"], *NEW,
                                          prefer_maintained_window=automatic))
    assert all(v["salesWindow"] == {"fromDate": expected[0], "toDate": expected[1]} for v in values)
    assert all(v["resources"]["inventory"]["records"][0]["available"] == "14" for v in values)
    sales_query = next(q for name, q in client.queries if name == "sales-orders")
    assert (sales_query["date_from"], sales_query["date_to"]) == expected
    if expected == OLD:
        assert all(v["resources"]["sales"]["coverage"] == "COMPLETE" for v in values)
        assert all(v["resources"]["sales"]["records"][0]["soldQty"] == "31" for v in values)
        assert all(any("2026-10-19 至 2026-11-18" in n for n in v["notices"]) for v in values)
    else:
        assert all(v["resources"]["sales"]["coverage"] == "PARTIAL" for v in values)
