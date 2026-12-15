import copy
import json
from pathlib import Path

from commerce_hub.modules.domain.inventory.query import query_inventory
from commerce_hub.modules.domain.replenishment_queue import replenishment_candidates, queue_page


def test_scan_evaluates_products_beyond_the_normal_query_page():
    b = json.loads(Path("fixtures/inventory/demo.json").read_text(encoding="utf8"))
    templates = {
        name: copy.deepcopy(group["records"][0]) for name, group in b["resources"].items() if group["records"]
    }
    for group in b["resources"].values():
        group["records"] = []
    b["resources"]["warehouses"]["records"] = [{"id": "W1", "name": "North", "timeZone": "Asia/Shanghai"}]
    for i in range(501):
        sku = f"ITEM-{i:04}"
        b["resources"]["products"]["records"].append(
            {**templates["products"], "id": sku, "productId": sku, "sku": sku}
        )
        b["resources"]["inventory"]["records"].append(
            {
                **templates["inventory"],
                "id": sku,
                "sku": sku,
                "stock": "0",
                "available": "0",
                "warehouseId": "W1",
                "storeId": "SA",
            }
        )
        b["resources"]["sales"]["records"].append(
            {**templates["sales"], "id": sku, "sku": sku, "warehouseId": "W1", "storeId": "SA"}
        )
    q = {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", "pageSize": 20, "storeIds": ["SA"]}
    normal = query_inventory(b, q)
    full = query_inventory(b, q, paginate=False)
    assert len(normal["rows"]) == 20
    assert len(full["rows"]) == full["pagination"]["totalRows"] == 501
    candidates = replenishment_candidates(full["rows"])
    assert len(candidates) == 501 and any(r["sku"] == "ITEM-0500" for r in candidates)


def test_warning_or_zero_sales_does_not_create_a_purchase_candidate():
    b = json.loads(Path("fixtures/inventory/demo.json").read_text(encoding="utf8"))
    for r in b["resources"]["sales"]["records"]:
        r["soldQty"] = "0"
    rows = query_inventory(b, {"dateFrom": "2026-11-01", "dateTo": "2026-11-10"}, paginate=False)["rows"]
    assert not replenishment_candidates(rows)
    rows = [r for r in rows if r["warehouseId"]]
    rows[0]["metrics"]["netGap"]["value"] = "10"
    rows[0]["metrics"]["replenishmentQty"]["value"] = None  # Missing box size: still needs attention.
    assert replenishment_candidates(rows) == [rows[0]]
    rows[0]["warehouseId"] = None
    assert not replenishment_candidates(rows)


def test_pending_approval_is_first_and_pagination_does_not_drop_records():
    rows = [
        {
            "id": str(i),
            "approvalState": "PENDING_APPROVAL" if i == 24 else "NOT_SUBMITTED",
            "riskLevel": "DANGER",
            "metrics": {"suggestedOrderDate": {"value": "2026-11-17"}},
        }
        for i in range(25)
    ]
    first, p = queue_page(rows, 1, 10)
    assert first[0]["id"] == "24" and p["totalRows"] == 25 and p["hasMore"]
    second, _ = queue_page(rows, 2, 10)
    last, p = queue_page(rows, 99, 10)
    assert p["page"] == 3 and not p["hasMore"]
    assert len({r["id"] for r in first + second + last}) == 25
    pending, p = queue_page(rows, 1, 10, "PENDING_APPROVAL")
    assert [r["id"] for r in pending] == ["24"] and p["totalRows"] == 1
