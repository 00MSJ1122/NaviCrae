import json
from pathlib import Path
from copy import deepcopy
import pytest
from commerce_hub.modules.domain.inventory.query import query_inventory
from commerce_hub.modules.domain.operations.supply import analyze_supply
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_inventory
from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import same_stock_version
from tests.unit.test_operations_supply import ASOF, bundle as supply_bundle, stock, values, codes


def inventory_bundle():
    return json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))


def row(b):
    return query_inventory(b, {"dateFrom": "2026-11-01", "dateTo": "2026-11-10",
                              "storeIds": ["SA"], "warehouseIds": ["W1"], "skus": ["TEE-R-M"]})["rows"][0]


def test_zero_sales_are_not_missing_erp_fields():
    b = inventory_bundle()
    for r in b["resources"]["sales"]["records"]:
        r["soldQty"] = "0"
    result = row(b)
    for key in ("coverDays", "stockoutDate", "suggestedOrderDate", "latestOrderDate"):
        assert result["metrics"][key]["status"] == "NOT_APPLICABLE"
        assert result["metrics"][key]["value"] is None
        assert "无需补录" in result["metrics"][key]["reason"]
        assert not any(g.startswith(key+":") for g in result["gaps"])
    assert result["metrics"]["salesQty"]["value"] == "0"


def test_missing_sales_remain_unknown_instead_of_not_applicable():
    b = inventory_bundle()
    b["resources"]["sales"]["coverage"] = "PARTIAL"
    result = row(b)
    assert result["metrics"]["stockoutDate"]["status"] == "UNCOMPUTABLE"
    assert result["metrics"]["dailyDemand"]["value"] is None


def versioned_bundle():
    b = inventory_bundle()
    b["sourceMode"] = "erp-readonly"
    batches = b["resources"]["batches"]["records"]
    inventory = b["resources"]["inventory"]["records"]
    i = next(r for r in inventory if r["sku"] == "TEE-R-M" and r["storeId"] == "SA" and r["warehouseId"] == "W1")
    a = next(r for r in batches if r["sku"] == i["sku"] and r["warehouseId"] == i["warehouseId"] and r["storeId"] == i["storeId"])
    i.update(revision=3, ledgerVersion=15, asOf="2026-11-13T00:00:01Z")
    a.update(id=i["id"], revision=3, ledgerVersion=15, asOf="2026-11-13T00:00:09Z")
    return b, i, a


def test_age_accepts_equal_record_and_ledger_versions_despite_different_read_times():
    b, i, a = versioned_bundle()
    assert row(b)["metrics"]["ageDays"]["value"] == "20"
    # Add another real batch. Reconcile each batch with its matching stock row.
    b["resources"]["inventory"]["records"].append({**i, "id": "new-batch", "stock": "10"})
    b["resources"]["batches"]["records"].append({**a, "id": "new-batch", "ageDays": "10", "remainingQty": "10"})
    assert row(b)["metrics"]["ageDays"]["value"] == "15"


@pytest.mark.parametrize("change", [{"revision": 4}, {"ledgerVersion": 16}, {"revision": None}, {"remainingQty": "9"}])
def test_age_rejects_changed_version_missing_version_or_quantity(change):
    b, i, a = versioned_bundle()
    a.update(change)
    a["asOf"] = i["asOf"]  # A matching response timestamp cannot override an explicit version mismatch.
    assert row(b)["metrics"]["ageDays"]["value"] is None


def test_age_does_not_guess_when_erp_reports_missing_ledger():
    b, i, a = versioned_bundle()
    a.update(ageDays=None, receivedAt="2026-10-24T00:00:00Z", sourceReason="NO_REAL_INBOUND_LEDGER")
    result = row(b)["metrics"]["ageDays"]
    assert result["value"] is None
    assert "真实入库流水" in result["reason"]


def test_no_stock_has_no_fillable_age_gap():
    b = inventory_bundle()
    i = b["resources"]["inventory"]["records"][0]
    i.update(stock="0", available="0")
    assert row(b)["metrics"]["ageDays"]["status"] == "NOT_APPLICABLE"


def test_version_match_requires_both_explicit_versions():
    assert same_stock_version({"revision": 1, "ledger_version": 0}, {"revision": "1", "ledger_version": "0"})
    assert not same_stock_version({}, {})
    assert not same_stock_version({"revision": 1, "ledger_version": 2}, {"revision": 1, "ledger_version": 3})


def test_erp_projection_keeps_business_batch_and_store_scope():
    rows = project_inventory([dict(id=2116, tenant_id=1, store_id=5, sku="S1", wid=7,
                                  batch_no="B-ONE", quantity=18, available=18)], 5, 1, ASOF)
    assert rows[0]["batchNo"] == "B-ONE"
    assert rows[0]["storeId"] == "5"


def test_distinct_batches_and_stores_are_additive_not_conflicts():
    rows = [stock(id="2116", storeId="5", batchNo="B-ONE", stock="18", reserved="0", frozen="0", unsellable="0", available="18"),
            stock(id="4036", storeId="5", batchNo="B-TWO", stock="12", reserved="0", frozen="0", unsellable="1", available="11"),
            stock(id="3076", storeId="6", batchNo="B-ONE", stock="18", reserved="0", frozen="0", unsellable="0", available="18")]
    result = analyze_supply(supply_bundle(inventory=rows), ASOF)
    assert "INVENTORY_SNAPSHOT_CONFLICT" not in codes(result)
    assert values(result)["inventory_available"] == "47"
    assert analyze_supply(supply_bundle(inventory=list(reversed(rows))), ASOF) == result


def test_same_batch_conflict_is_still_reported_and_historical_copy_is_not_added():
    a = stock(storeId="5", batchNo="B")
    conflict = stock(id="second", storeId="5", batchNo="B", stock="11", available="7")
    result = analyze_supply(supply_bundle(inventory=[a, conflict]), ASOF)
    assert "INVENTORY_SNAPSHOT_CONFLICT" in codes(result)
    assert values(result)["inventory_available"] is None
    old = {**a, "id": "old", "asOf": "2026-11-12T00:00:00+08:00", "available": "5", "stock": "9"}
    assert values(analyze_supply(supply_bundle(inventory=[a, old]), ASOF))["inventory_available"] == "6"


def test_zero_denominators_are_explained_without_creating_fillable_metric_gaps():
    b = inventory_bundle()
    for r in b["resources"]["history"]["records"]:
        r.update(stock="0", available="0")
    for r in b["resources"]["inbounds"]["records"]:
        r["quantity"] = "0"
    for r in b["resources"]["quality"]["records"]:
        r.update(inspectedQty="0", defectiveQty="0")
    result = row(b)
    for key in ("sellThrough", "turnover", "defectRate"):
        assert result["metrics"][key]["value"] is None
        assert result["metrics"][key]["status"] == "NOT_APPLICABLE"
        assert not any(g.startswith(key+":") for g in result["gaps"])
    assert result["inspected"] == "0"
    assert "采购前仍须核验质量" in result["metrics"]["defectRate"]["reason"]
