from copy import deepcopy
from decimal import Decimal as D
import pytest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.domain.metrics.advertising import aggregate_advertising, aggregate_store_spend
from performance_samples import ads, comparison


def test_aggregate_before_divide_independent_expected():
    w = aggregate_advertising(ads())["current"]["values"]
    assert {k: w[k] for k in ("impressions", "clicks", "attributed_orders", "spend", "attributed_sales")} == {
        "impressions": D(4000), "clicks": D(100), "attributed_orders": D(10), "spend": D(100), "attributed_sales": D(500)}
    assert [w[k] for k in ("ctr", "attributed_order_click_ratio", "cpc", "cpa", "acos", "roas")] == [D(".025"), D(".1"), D(1), D(10), D(".2"), D(5)]


def test_zero_denominator_is_not_missing_spend():
    b = ads()
    b["current"]["rows"] = [b["current"]["rows"][0]]
    b["current"]["rows"][0].update(clicks=0, attributedOrders=0, attributedSalesCents=0)
    w = aggregate_advertising(b)["current"]["values"]
    assert w["ctr"] == D(0) and w["roas"] == D(0)
    assert all(w[k] is None for k in ("attributed_order_click_ratio", "cpc", "cpa", "acos"))


def test_duplicate_conflict_and_mixed_projection():
    b = ads()
    b["current"]["rows"].append(deepcopy(b["current"]["rows"][0]))
    assert aggregate_store_spend(b) == D(100)
    b["current"]["rows"][-1]["spendCents"] = 9999
    with pytest.raises(HubError, match="SOURCE_VERSION_CONFLICT"):
        aggregate_advertising(b)
    b = ads()
    b["current"]["rows"][0]["projectionLevel"] = "KEYWORD"
    with pytest.raises(HubError, match="AD_MIXED_PROJECTION_LEVEL"):
        aggregate_advertising(b)


def test_immature_or_different_definition_cannot_compare():
    b = comparison(ads())
    assert aggregate_advertising(b)["delta"]["spend"] == D(0)
    b["baseline"]["mature"] = False
    assert aggregate_advertising(b)["delta"] == {}
    b["baseline"]["definition"]["attributionWindowDays"] = 14
    w = aggregate_advertising(b)
    assert not w["delta"] and w["baseline"]["values"]["spend"] == D(100)


def test_missing_clicks_does_not_erase_spend_or_create_visits():
    b = ads()
    b["current"]["rows"][0]["clicks"] = None
    w = aggregate_advertising(b)["current"]
    assert w["values"]["spend"] == D(100) and w["values"]["ctr"] is None
    assert not any("visits" in g["description"] or "paidOrders" in g["description"] for g in w["gaps"])


def test_partial_coverage_and_campaign_not_full_store():
    b = ads()
    b["current"]["coverage"] = "PARTIAL"
    w = aggregate_advertising(b)["current"]
    assert w["values"]["spend"] is None and w["values"]["observed_spend"] == D(100)
    b["query"]["campaignId"] = "1"
    with pytest.raises(HubError, match="FULL_STORE_AD_SPEND_REQUIRED"):
        aggregate_store_spend(b)


def test_empty_scope_and_count_definition_are_not_guessed():
    b = ads()
    b["current"]["rows"] = []
    w = aggregate_advertising(b)["current"]
    assert w["values"]["spend"] == D(0) and w["values"]["ctr"] is None
    b["current"]["coverage"] = "UNAVAILABLE"
    assert aggregate_advertising(b)["current"]["quality"] == "UNAVAILABLE"
    b = ads()
    b["current"]["rows"][0]["clicks"] = 1001
    with pytest.raises(HubError, match="AD_COUNT_DEFINITION_VIOLATION"):
        aggregate_advertising(b)
