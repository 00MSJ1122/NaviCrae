import json
from pathlib import Path
from commerce_hub.modules.domain.inventory.query import query_inventory


def test_stockout_and_order_dates_use_beijing_business_calendar():
    b = json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))
    b["stockObservedAt"] = "2026-11-13T16:30:00Z"
    b["capturedAt"] = "2026-11-13T16:31:00Z"
    for r in b["resources"]["inventory"]["records"]:
        r["asOf"] = b["stockObservedAt"]
    result = query_inventory(
        b,
        {
            "dateFrom": "2026-11-01",
            "dateTo": "2026-11-10",
            "skus": ["TEE-R-M"],
            "warehouseIds": ["W1"],
            "storeIds": ["SA"],
        },
    )
    assert result["rows"][0]["metrics"]["stockoutDate"]["value"] == "2026-11-17"


def test_uncatalogued_inventory_sku_remains_visible():
    b = json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))
    r = b["resources"]["inventory"]["records"][0]
    b["resources"]["inventory"]["records"].append({**r, "id": "orphan", "sku": "ORPHAN"})
    result = query_inventory(
        b, {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", "skus": ["ORPHAN"], "storeIds": ["SA"]}
    )
    assert len(result["rows"]) == 1 and result["rows"][0]["metrics"]["stock"]["value"] == r["stock"]


def test_quantities_of_different_units_are_not_merged():
    b = json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))
    for r in b["resources"]["inventory"]["records"]:
        r["unit"] = "box" if r["sku"] == "TEE-R-L" else "piece"
    result = query_inventory(
        b,
        {
            "dateFrom": "2026-11-01",
            "dateTo": "2026-11-10",
            "skus": ["TEE-R-M", "TEE-R-L"],
            "warehouseIds": ["W1"],
            "storeIds": ["SA"],
        },
    )
    assert result["summary"]["metrics"]["stock"]["value"] is None
    assert "单位" in result["summary"]["metrics"]["stock"]["reason"]


def test_zero_inventory_with_proven_zero_demand_is_not_urgent_replenishment():
    b = json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))
    for row in b["resources"]["inventory"]["records"]:
        if row["sku"] == "TEE-R-M" and row["warehouseId"] == "W1" and row["storeId"] == "SA":
            row["available"] = "0"
    for row in b["resources"]["sales"]["records"]:
        if row["sku"] == "TEE-R-M" and row["warehouseId"] == "W1" and row["storeId"] == "SA":
            row["soldQty"] = "0"
            row["openDemandQty"] = "0"
    r = query_inventory(
        b,
        {
            "dateFrom": "2026-11-01",
            "dateTo": "2026-11-10",
            "skus": ["TEE-R-M"],
            "warehouseIds": ["W1"],
            "storeIds": ["SA"],
        },
    )["rows"][0]
    assert r["riskLevel"] != "DANGER"
    assert r["metrics"]["replenishmentQty"]["value"] == "0"


def test_quality_block_explicitly_pauses_procurement_advice():
    b = json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))
    for row in b["resources"]["quality"]["records"]:
        row["blocked"] = True
    r = query_inventory(
        b,
        {
            "dateFrom": "2026-11-01",
            "dateTo": "2026-11-10",
            "skus": ["TEE-R-M"],
            "warehouseIds": ["W1"],
            "storeIds": ["SA"],
        },
    )["rows"][0]
    assert any("暂停" in text for text in r["advice"])
