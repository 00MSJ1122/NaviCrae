import json
from pathlib import Path

from commerce_hub.modules.domain.inventory.query import query_inventory
from commerce_hub.modules.integrations.inventory import combine_bundles
from commerce_hub.entrypoints.api.routers.inventory import options


def bundle():
    return json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))


def run(b, **kw):
    return query_inventory(
        b,
        dict(
            dateFrom="2026-11-01",
            dateTo="2026-11-10",
            skus=["TEE-R-M"],
            storeIds=["SA"],
            warehouseIds=["W1"],
            **kw,
        ),
    )


def test_same_row_mixed_units_blocks_stock_and_purchase_derivations():
    b = bundle()
    row = b["resources"]["inventory"]["records"][0]
    b["resources"]["inventory"]["records"].append({**row, "id": "box-batch", "unit": "box"})
    m = run(b)["rows"][0]["metrics"]
    for name in (
        "stock",
        "available",
        "forecastQty",
        "replenishmentQty",
        "replenishmentAmount",
        "stockoutDate",
    ):
        assert m[name]["value"] is None, name
    assert "单位" in m["available"]["reason"]


def test_large_cover_days_preserves_row_and_marks_date_out_of_calendar():
    b = bundle()
    b["resources"]["inventory"]["records"][0]["available"] = "1000000000000"
    m = run(b)["rows"][0]["metrics"]
    assert m["coverDays"]["value"] is not None
    assert m["stockoutDate"]["value"] is None
    assert "日期范围" in m["stockoutDate"]["reason"]


def test_history_endpoints_accept_equivalent_utc_business_midnight():
    b = bundle()
    b["resources"]["history"]["records"][0]["asOf"] = "2026-10-31T16:00:00Z"
    b["resources"]["history"]["records"][1]["asOf"] = "2026-11-10T15:59:59Z"
    m = run(b)["rows"][0]["metrics"]
    assert m["sellThrough"]["value"] == "0.5"
    assert m["turnover"]["value"] == "1"


def test_history_does_not_accept_utc_clock_that_is_not_beijing_opening():
    b = bundle()
    b["resources"]["history"]["records"][0]["asOf"] = "2026-11-01T00:00:00Z"
    assert run(b)["rows"][0]["metrics"]["sellThrough"]["value"] is None


def test_missing_event_time_does_not_create_known_zero_or_sellthrough():
    b = bundle()
    key = {k: b["resources"]["inventory"]["records"][0][k] for k in ("sku", "warehouseId", "storeId")}
    b["resources"]["losses"]["records"] = [{**key, "id": "lost", "quantity": "7", "status": "CONFIRMED"}]
    b["resources"]["inbounds"]["records"][0].pop("occurredAt")
    m = run(b)["rows"][0]["metrics"]
    assert m["loss"]["value"] is None
    assert m["sellThrough"]["value"] is None


def test_product_conflict_is_local_to_sku_and_ambiguous_color_not_filterable():
    b = bundle()
    b["resources"]["products"]["records"].append(
        {**b["resources"]["products"]["records"][0], "color": "green"}
    )
    result = query_inventory(b, {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", "storeIds": ["SA"]})
    good = next(r for r in result["rows"] if r["sku"] == "TEE-R-L")
    assert good["metrics"]["leadDays"]["value"] == "5"
    bad = next(r for r in result["rows"] if r["sku"] == "TEE-R-M")
    assert bad["color"] is None and "PRODUCT_METADATA_CONFLICT" in bad["riskCodes"]
    assert run(b, colors=["red"])["rows"] == []


def test_related_rows_are_limited_to_current_page_skus():
    b = bundle()
    key = b["resources"]["inventory"]["records"][0]
    b["resources"]["inventory"]["records"].append(
        {**key, "id": "l-other", "sku": "TEE-R-L", "warehouseId": "W2"}
    )
    result = query_inventory(
        b,
        {
            "dateFrom": "2026-11-01",
            "dateTo": "2026-11-10",
            "storeIds": ["SA"],
            "warehouseIds": ["W1"],
            "pageSize": 1,
        },
    )
    assert {r["sku"] for r in result["relatedRows"]} <= {r["sku"] for r in result["rows"]}
    assert result["pagination"]["totalSkus"] > 1


def test_sku_options_include_uncatalogued_authorized_facts():
    b = bundle()
    b["resources"]["inventory"]["records"].append(
        {**b["resources"]["inventory"]["records"][0], "id": "orphan", "sku": "ORPHAN"}
    )
    assert "ORPHAN" in options(b)["skus"]


def test_lead_override_has_query_evidence():
    assert run(bundle(), leadDaysOverride=10)["rows"][0]["metrics"]["leadDays"]["sourceRefs"] == [
        "query:leadDaysOverride"
    ]


def test_combined_stores_keep_own_observation_and_resource_coverage():
    a, b = bundle(), bundle()
    for value, sid, day in ((a, "SA", "13"), (b, "SB", "15")):
        value["storeIds"] = [sid]
        value["catalogScopeStoreIds"] = []
        value["stockObservedAt"] = f"2026-11-{day}T00:00:00+08:00"
        for g in value["resources"].values():
            g["records"] = [r for r in g["records"] if not r.get("storeId") or r["storeId"] == sid]
    a["resources"]["inventory"]["coverage"] = "PARTIAL"
    # Give SB the same stock and demand but an independent observation date.
    for name in ("inventory", "sales"):
        b["resources"][name]["records"] = [
            {**r, "storeId": "SB", "id": "SB-" + r["id"]}
            for r in bundle()["resources"][name]["records"]
            if r.get("storeId") == "SA"
        ]
    result = query_inventory(
        combine_bundles([a, b]),
        {"dateFrom": "2026-11-01", "dateTo": "2026-11-10", "skus": ["TEE-R-M"], "warehouseIds": ["W1"]},
    )
    rows = {r["storeId"]: r for r in result["rows"]}
    assert rows["SA"]["metrics"]["available"]["value"] is None
    assert rows["SB"]["metrics"]["available"]["value"] == "5"
    assert rows["SB"]["metrics"]["stockoutDate"]["value"] == "2026-11-18"
    assert rows["SB"]["sourceDataAsOf"] == b["stockObservedAt"]
    assert result["source"]["stockObservationRange"] == {
        "from": a["stockObservedAt"],
        "to": b["stockObservedAt"],
    }
