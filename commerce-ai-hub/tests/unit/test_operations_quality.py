import pytest
from commerce_hub.modules.domain.operations.quality import (
    analyze_quality_trends,
    current_cohorts,
    supply_quality_signals,
)

ASOF = "2026-10-01T00:00:00Z"


def point(id, start, end, numerator, denominator, sku="s1", definition="mature-30d"):
    return {
        "id": id,
        "sku": sku,
        "definitionId": definition,
        "periodFrom": start,
        "periodTo": end,
        "matureAt": end,
        "maturedOrders": str(denominator),
        "qualityComplaints": str(numerator),
    }


def sample():
    return {
        "resources": {
            "cohorts": {
                "status": "AVAILABLE",
                "coverage": "COMPLETE",
                "records": [
                    point("p", "2026-08-01T00:00:00Z", "2026-08-31T00:00:00Z", 1, 100),
                    point("c", "2026-08-31T00:00:00Z", "2026-09-30T00:00:00Z", 3, 100),
                ],
            },
            "voices": {"status": "AVAILABLE", "coverage": "COMPLETE", "records": []},
        }
    }


def test_comparable_mature_cohorts_report_increase_and_latest_point():
    b = sample()
    v = analyze_quality_trends(b, ASOF)
    m = {m["code"]: m for m in v["metrics"]}
    assert m["quality_rate_previous:s1"]["value"] == "0.01"
    assert m["quality_rate_latest:s1"]["value"] == "0.03"
    assert m["quality_rate_change:s1"]["value"] == "0.02"
    assert any(f["code"] == "QUALITY_TREND_UP" for f in v["findings"])
    assert [r["id"] for r in current_cohorts(b, ASOF)] == ["c"]
    assert m["quality_rate_previous:s1"]["window"]["to"] == "2026-08-31T00:00:00Z"


@pytest.mark.parametrize("case", ["overlap", "definition", "zero", "future", "conflict", "missing"])
def test_quality_trend_does_not_compare_incompatible_or_unknown_cohorts(case):
    b = sample()
    rows = b["resources"]["cohorts"]["records"]
    if case == "overlap":
        rows[1]["periodFrom"] = "2026-08-15T00:00:00Z"
    if case == "definition":
        rows[1]["definitionId"] = "another-definition"
    if case == "zero":
        rows[1]["maturedOrders"] = "0"
    if case == "future":
        rows[1]["matureAt"] = "2026-11-01T00:00:00Z"
    if case == "conflict":
        rows.append({**rows[1], "id": "conflicting", "qualityComplaints": "9"})
    if case == "missing":
        rows[1].pop("periodTo")
    value = analyze_quality_trends(b, ASOF)
    assert value["gaps"]
    assert not any(
        m["code"].startswith("quality_rate_change") and m["value"] is not None for m in value["metrics"]
    )


def test_after_sales_quality_is_consumed_by_supply_without_automatic_purchase_action():
    b = sample()
    b["resources"]["voices"]["records"] = [
        {
            "id": "v",
            "sourceId": "msg",
            "sku": "s1",
            "category": "QUALITY",
            "occurredAt": "2026-09-29T00:00:00Z",
        }
    ]
    value = supply_quality_signals(b, ASOF)
    assert any(f["stage"] == "09" and f["sku"] == "s1" for f in value["findings"])
    assert any(x["code"] == "REVIEW_REPLENISHMENT_QUALITY" for x in value["suggestions"])
    assert all("execute" not in x for x in value["suggestions"])


def test_identical_period_reimports_are_deduplicated():
    b = sample()
    rows = b["resources"]["cohorts"]["records"]
    rows.append({**rows[1], "id": "another-import"})
    value = analyze_quality_trends(b, ASOF)
    assert not value["gaps"]
    assert len(value["metrics"]) == 3
    assert len(current_cohorts(b, ASOF)) == 1


def test_declining_rate_retains_signed_change_without_upward_alert():
    b = sample()
    b["resources"]["cohorts"]["records"][1]["qualityComplaints"] = "0"
    value = analyze_quality_trends(b, ASOF)
    assert next(m["value"] for m in value["metrics"] if m["code"] == "quality_rate_change:s1") == "-0.01"
    assert not value["findings"]


def test_single_period_has_no_invented_trend_but_current_point_is_usable():
    b = sample()
    b["resources"]["cohorts"]["records"].pop(0)
    assert len(current_cohorts(b, ASOF)) == 1
    value = analyze_quality_trends(b, ASOF)
    assert value["gaps"] and not value["metrics"]


def test_incomplete_cohort_coverage_does_not_prove_quality_rate():
    b = sample()
    b["resources"]["cohorts"]["coverage"] = "PARTIAL"
    assert current_cohorts(b, ASOF) == []
    assert not analyze_quality_trends(b, ASOF)["metrics"]
    assert not supply_quality_signals(b, ASOF)["findings"]


def test_conflicting_id_cannot_be_moved_between_skus():
    b = sample()
    rows = b["resources"]["cohorts"]["records"]
    rows.append({**rows[1], "sku": "other"})
    assert current_cohorts(b, ASOF) == []
    assert not analyze_quality_trends(b, ASOF)["metrics"]


@pytest.mark.parametrize("stamp", [None, "2026-09-29T00:00:00", "2026-11-01T00:00:00Z"])
def test_unknown_or_future_voice_is_not_an_observed_supply_signal(stamp):
    b = {
        "resources": {
            "voices": {
                "status": "AVAILABLE",
                "records": [{"id": "v", "sku": "s1", "category": "QUALITY", "occurredAt": stamp}],
            }
        }
    }
    assert not supply_quality_signals(b, ASOF)["findings"]
    assert not supply_quality_signals(b, ASOF)["gaps"]


def test_conflicting_voice_classification_retains_observed_quality_risk_without_count():
    b = {
        "resources": {
            "voices": {
                "status": "AVAILABLE",
                "records": [
                    {
                        "id": "v",
                        "sourceId": "same",
                        "sku": "s1",
                        "category": category,
                        "occurredAt": "2026-09-29T00:00:00Z",
                    }
                    for category in ("QUALITY", "OTHER")
                ],
            }
        }
    }
    value = supply_quality_signals(b, ASOF)
    assert len(value["findings"]) == 1
    assert not value["metrics"]
