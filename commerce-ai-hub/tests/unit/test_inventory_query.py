import copy
import json
from itertools import combinations
from pathlib import Path

import pytest

from commerce_hub.modules.domain.inventory.query import query_inventory


@pytest.fixture
def bundle():
    return json.loads(Path("fixtures/inventory/demo.json").read_text(encoding="utf-8"))


def query(bundle, **changes):
    return query_inventory(bundle, {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", **changes})


def first(bundle, **changes):
    return query(bundle, skus=["TEE-R-M"], warehouseIds=["W1"], storeIds=["SA"], **changes)["rows"][0]


def test_complete_variant_catalog_and_row_identity(bundle):
    result = query(bundle)
    assert result["pagination"]["totalSkus"] == 4
    assert len({r["id"] for r in result["rows"]}) == len(result["rows"])
    assert len([r for r in result["rows"] if r["sku"] == "TEE-R-M"]) == 3
    assert next(r for r in result["rows"] if r["sku"] == "SOCK-X")["metrics"]["stock"]["value"] is None


@pytest.mark.parametrize(
    "filters,expected",
    [
        ({"productIds": ["TEE"]}, {"TEE-R-M", "TEE-R-L", "TEE-B-M"}),
        ({"colors": ["red", "blue"], "sizes": ["M"], "productIds": ["TEE"]}, {"TEE-R-M", "TEE-B-M"}),
        ({"colors": ["red"], "sizes": ["L"]}, {"TEE-R-L"}),
        ({"productName": "blue"}, {"TEE-B-M"}),
        ({"productIds": ["SOCK"], "colors": ["red"]}, set()),
    ],
)
def test_dimension_or_and(bundle, filters, expected):
    assert {r["sku"] for r in query(bundle, **filters)["rows"]} == expected


def test_stock_daily_cover_and_policy(bundle):
    row = first(bundle)
    m = row["metrics"]
    assert m["available"]["value"] == "5"
    assert m["dailyDemand"]["value"] == "2"
    assert m["coverDays"]["value"] == "2.5"
    assert m["targetStock"]["value"] == "24"
    assert m["netGap"]["value"] == "19"
    assert m["replenishmentQty"]["value"] == "24"
    assert m["replenishmentAmount"]["value"] == "240"
    assert row["eligibleSupply"] is None  # One ETA is absent: manual confirmation required.
    assert m["stockoutDate"]["value"] == "2026-11-16"
    assert row["riskLevel"] == "DANGER"


def test_quantity_rates_use_exact_historical_endpoints(bundle):
    m = first(bundle)["metrics"]
    assert m["sellThrough"]["value"] == "0.5"
    assert m["turnover"]["value"] == "1"
    bundle["resources"]["history"]["records"] = []
    m = first(bundle)["metrics"]
    assert m["sellThrough"]["value"] is None
    assert m["turnover"]["value"] is None


def test_late_and_unknown_arrivals_do_not_deduct_gap(bundle):
    row = first(bundle)
    assert row["metrics"]["inTransit"]["value"] == "14"
    assert "LATE_ARRIVAL" in row["riskCodes"]
    assert "UNKNOWN_ARRIVAL_ETA" in row["riskCodes"]


def test_exact_dedup_and_conflict(bundle):
    records = bundle["resources"]["inventory"]["records"]
    records.append(copy.deepcopy(records[0]))
    assert first(bundle)["metrics"]["stock"]["value"] == "10"
    records.append({**records[0], "stock": "99"})
    assert first(bundle)["metrics"]["stock"]["status"] == "CONFLICT"


def test_partial_sales_and_missing_policy_stay_unknown(bundle):
    bundle["resources"]["sales"]["coverage"] = "PARTIAL"
    assert first(bundle)["metrics"]["dailyDemand"]["value"] is None
    bundle["resources"]["sales"]["coverage"] = "COMPLETE"
    bundle["resources"]["products"]["records"][0]["pack"] = None
    row = first(bundle)
    assert row["metrics"]["replenishmentQty"]["value"] is None
    assert row["metrics"]["netGap"]["value"] == "19"


def test_zero_demand_no_fake_stockout(bundle):
    for row in bundle["resources"]["sales"]["records"]:
        row["soldQty"] = "0"
    m = first(bundle)["metrics"]
    assert m["dailyDemand"]["value"] == "0"
    assert m["stockoutDate"]["value"] is None
    assert m["coverDays"]["value"] is None


def test_related_rows_scope_and_summary_excludes_related(bundle):
    result = query(bundle, skus=["TEE-R-M"], warehouseIds=["W1"], storeIds=["SA"])
    assert len(result["rows"]) == 1
    assert len(result["relatedRows"]) == 1
    assert result["relatedRows"][0]["warehouseId"] == "W2"
    assert result["summary"]["metrics"]["stock"]["value"] == "10"
    assert "turnover" not in result["summary"]["metrics"]


def test_pagination_counts_before_paging_and_no_mutation(bundle):
    before = copy.deepcopy(bundle)
    result = query(bundle, pageSize=1)
    assert len(result["rows"]) == 1
    assert result["pagination"]["totalRows"] == 7
    assert result["pagination"]["hasMore"]
    assert query(bundle, pageSize=1, page=2)["rows"][0]["id"] != result["rows"][0]["id"]
    assert bundle == before


def test_age_reconciliation_and_missing_unit_history(bundle):
    assert first(bundle)["metrics"]["ageDays"]["value"] == "20"
    bundle["resources"]["batches"]["records"][0]["remainingQty"] = "9"
    assert first(bundle)["metrics"]["ageDays"]["value"] is None
    bundle["resources"]["history"]["records"][0]["unit"] = "box"
    assert first(bundle)["metrics"]["turnover"]["value"] is None


def test_invalid_period_rejected(bundle):
    with pytest.raises(ValueError):
        query(bundle, dateFrom="2026-11-11")


def test_unknown_arrivals_only_conditional_plan_and_transit_unknown(bundle):
    bundle["resources"]["arrivals"] = {
        "status": "UNAVAILABLE",
        "coverage": "PARTIAL",
        "reason": "no verified purchase attribution",
        "records": [],
    }
    bundle["resources"]["inventory"]["records"][0]["inTransit"] = None
    m = first(bundle)["metrics"]
    assert m["inTransit"]["value"] is None
    assert m["netGap"]["value"] == "19"
    assert m["replenishmentQty"]["value"] == "24"
    assert m["replenishmentQty"]["status"] == "ESTIMATED"
    assert "未扣减未核验在途" in m["replenishmentQty"]["reason"]


def test_partial_sales_explicit_complete_scope_can_compute(bundle):
    bundle["resources"]["sales"]["coverage"] = "PARTIAL"
    bundle["resources"]["sales"]["records"][0]["coverage"] = "COMPLETE"
    assert first(bundle)["metrics"]["dailyDemand"]["value"] == "2"
    bundle["resources"]["sales"]["records"][0]["coverage"] = "PARTIAL"
    assert first(bundle)["metrics"]["dailyDemand"]["value"] is None


def test_sales_window_mismatch_and_partial_inventory_never_invent_total(bundle):
    bundle["resources"]["sales"]["records"][0]["fromDate"] = "2026-11-02"
    assert first(bundle)["metrics"]["dailyDemand"]["value"] is None
    bundle["resources"]["inventory"]["coverage"] = "PARTIAL"
    assert first(bundle)["metrics"]["stock"]["value"] is None


def test_exact_endpoint_times_no_current_inventory_fallback(bundle):
    history = bundle["resources"]["history"]["records"]
    history[0]["asOf"] = "2026-11-01T01:00:00+08:00"
    assert first(bundle)["metrics"]["sellThrough"]["value"] is None
    assert first(bundle)["metrics"]["turnover"]["value"] is None


def test_order_dates_current_observation_and_override(bundle):
    m = first(bundle)["metrics"]
    assert m["latestOrderDate"]["value"] == "2026-11-04"
    assert m["suggestedOrderDate"]["value"] == "2026-11-13"
    assert first(bundle, leadDaysOverride=0)["metrics"]["targetStock"]["value"] == "14"


def test_loss_must_be_explicit_and_period_bounded(bundle):
    group = bundle["resources"]["losses"]
    group["records"] = [
        {
            "id": "L1",
            "sku": "TEE-R-M",
            "warehouseId": "W1",
            "storeId": "SA",
            "quantity": "3",
            "occurredAt": "2026-11-05",
            "status": "CONFIRMED",
        },
        {
            "id": "L2",
            "sku": "TEE-R-M",
            "warehouseId": "W1",
            "storeId": "SA",
            "quantity": "9",
            "occurredAt": "2026-10-05",
            "status": "CONFIRMED",
        },
    ]
    assert first(bundle)["metrics"]["loss"]["value"] == "3"
    group["status"] = "UNAVAILABLE"
    group["records"] = []
    assert first(bundle)["metrics"]["loss"]["value"] is None


def test_fixed_metrics_and_definitions_every_unknown_row(bundle):
    result = query(bundle, skus=["SOCK-X"])
    assert all(set(r["metrics"]) == set(result["metricDefinitions"]) for r in result["rows"])
    assert all(r["productId"] == "SOCK" and r["color"] is None for r in result["rows"])


def test_store_scope_does_not_leak_related_rows(bundle):
    result = query(bundle, skus=["TEE-R-M"], warehouseIds=["W2"], storeIds=["SA"])
    assert all(r["storeId"] == "SA" for r in result["rows"] + result["relatedRows"])
    assert not query(bundle, storeIds=["UNAUTHORIZED"])["rows"]


def test_fixture_matches_normalized_bundle_contract(bundle):
    from commerce_hub.contracts.inventory import validate_inventory_bundle

    assert validate_inventory_bundle(bundle)["schemaVersion"] == "inventory-explorer-v1"


def test_cross_scope_conflict_cannot_hide_physical_row(bundle):
    record = bundle["resources"]["inventory"]["records"][0]
    bundle["resources"]["inventory"]["records"].append({**record, "warehouseId": "W3"})
    result = query(bundle, skus=["TEE-R-M"], storeIds=["SA"])
    row = next(r for r in result["rows"] if r["warehouseId"] == "W3")
    assert row["metrics"]["stock"]["status"] == "CONFLICT"


def test_all_dimension_combinations_match_reference_scope(bundle):
    baseline = query(bundle)["rows"]
    dimensions = [
        ("productIds", "productId", ["TEE"]),
        ("skus", "sku", ["TEE-R-M", "TEE-R-L"]),
        ("colors", "color", ["red"]),
        ("sizes", "size", ["M"]),
        ("warehouseIds", "warehouseId", ["W1"]),
        ("storeIds", "storeId", ["SA"]),
    ]
    for count in range(1, len(dimensions) + 1):
        for combination in combinations(dimensions, count):
            filters = {q: values for q, _, values in combination}
            stores = filters.get("storeIds", bundle["storeIds"])
            scope = [r for r in baseline if r["storeId"] in stores]
            present = {r["sku"] for r in scope}
            for product in bundle["resources"]["products"]["records"]:
                if product["sku"] not in present:
                    scope.extend(
                        {
                            **product,
                            "warehouseId": None,
                            "storeId": store,
                            "id": product["sku"] + "||" + store,
                        }
                        for store in stores
                    )
            expected = {r["id"] for r in scope if all(r[field] in values for _, field, values in combination)}
            actual = query(bundle, **filters)
            assert {r["id"] for r in actual["rows"]} == expected, filters
            assert actual["pagination"]["totalRows"] == len(expected)


def test_fixture_contains_all_primary_risk_categories(bundle):
    assert {"DANGER", "REPLENISH", "UNKNOWN"} <= {r["riskLevel"] for r in query(bundle)["rows"]}


@pytest.mark.parametrize("term,expected", [("tee-r", {"TEE-R-M", "TEE-R-L"}), ("tee-b-m", {"TEE-B-M"})])
def test_product_search_matches_partial_sku_case_insensitively(bundle, term, expected):
    assert {row["sku"] for row in query(bundle, productName=term)["rows"]} == expected


def test_completion_filter_runs_before_pagination_and_excludes_complete_rows(bundle):
    from commerce_hub.modules.domain.data_quality import issues_for_fact, row_fact

    from commerce_hub.modules.domain.data_quality import scope_key

    bundle["manualCompletions"] = {scope_key("TEE-R-M", "SA", "W1"): {"scopeKey": scope_key("TEE-R-M", "SA", "W1"), "values": {"existingSupply": "0", "inspected": 20, "defective": 0}}}
    all_rows = query(bundle)["rows"]
    expected = [row["id"] for row in all_rows if issues_for_fact(row_fact(row))]
    assert len(expected) < len(all_rows)
    base = {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", "pageSize": 1}
    actual = []
    for page in range(1, len(expected) + 1):
        result = query_inventory(bundle, {**base, "page": page}, incomplete_only=True)
        assert result["pagination"]["totalRows"] == len(expected)
        assert result["pagination"]["hasMore"] == (page < len(expected))
        assert len(result["rows"]) == 1
        actual.append(result["rows"][0]["id"])
    assert actual == expected



def test_shortage_advice_uses_existing_supplier_policy_and_quality(bundle):
    bundle["resources"]["arrivals"]["records"] = []
    row = first(bundle)
    advice = " ".join(row["advice"])
    assert "当前净缺口 19 件" in advice
    assert "建议补货 24 件" in advice
    assert "起订量 12 件、箱规 6 件" in advice
    assert "供应商：Demo supplier；已关联质检数据" in advice
    assert "审批通过后安排补货" in advice
    assert "请核验供应商" not in advice
    assert {"NET_GAP", "STOCKOUT_BEFORE_LEAD"} <= set(row["riskCodes"])


@pytest.mark.parametrize("missing,label", [("supplierName", "供应商"), ("moq", "起订量"), ("pack", "箱规")])
def test_shortage_advice_requests_only_missing_policy(bundle, missing, label):
    bundle["resources"]["products"]["records"][0][missing] = None
    advice = " ".join(first(bundle)["advice"])
    assert "请先补齐" + label + "，" in advice
    assert "已关联质检数据" not in advice
    if missing != "supplierName":
        assert "建议补货 24 件" not in advice


@pytest.mark.parametrize("quality", ["missing", "blocked", "empty_sample"])
def test_shortage_advice_keeps_quality_gates(bundle, quality):
    records = bundle["resources"]["quality"]["records"]
    if quality == "missing":
        records.clear()
    elif quality == "empty_sample":
        records[0].update(inspectedQty="0", defectiveQty="0")
    else:
        records[0]["blocked"] = True
    row = first(bundle)
    advice = " ".join(row["advice"])
    assert "建议补货 24 件" in advice
    assert "已关联质检数据" not in advice
    assert "质量阻断解除并审批通过" in advice if quality == "blocked" else "完成质量核验并审批通过" in advice
    if quality == "blocked":
        assert "QUALITY_BLOCKED" in row["riskCodes"]


def test_sufficient_stock_does_not_receive_shortage_advice(bundle):
    for product in bundle["resources"]["products"]["records"]:
        product["leadDays"] = "0"
    row = first(bundle, safetyDays=0)
    assert row["metrics"]["netGap"]["value"] == "0"
    assert not any("当前净缺口" in text for text in row["advice"])


def test_demo_history_rates_keep_values_and_provenance(bundle):
    bundle["resources"]["history"]["records"][0]["reason"] = "用户授权指标演示；期初库存为演示推演数据"
    m = first(bundle)["metrics"]
    for key, value in (("sellThrough", "0.5"), ("turnover", "1")):
        assert m[key]["value"] == value
        assert m[key]["status"] == "ESTIMATED"
        assert "用户授权指标演示" in m[key]["reason"]
    bundle["resources"]["history"]["records"] = []
    assert first(bundle)["metrics"]["turnover"]["value"] is None
