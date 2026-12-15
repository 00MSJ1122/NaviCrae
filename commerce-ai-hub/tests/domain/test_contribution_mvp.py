from copy import deepcopy
from decimal import Decimal as D
import pytest
from pydantic import ValidationError
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.domain.metrics.contribution import calculate_contribution
from performance_samples import finance, ads, comparison


def test_full_independent_expected():
    w = calculate_contribution(finance())
    assert w["current"]["values"]["contribution_before_ads"] == D("50")
    assert w["current"]["values"]["contribution_rate"] == D(".5")
    assert w["current"]["quality"] == "COMPLETE"


def test_missing_fee_is_partial_not_zero():
    b = finance()
    b["current"]["orders"][0]["fulfillmentCost"] = None
    w = calculate_contribution(b)["current"]
    assert w["values"]["contribution_before_ads"] is None
    assert w["values"]["known_contribution_before_ads"] == D("55")
    assert w["values"]["paid_ex_tax"] == D("100")
    assert w["quality"] == "PARTIAL"


def test_cumulative_revision_and_duplicates():
    b = finance()
    first = b["current"]["orders"][0]
    first["refundTotal"] = "20"
    second = {**deepcopy(first), "refundTotal": "37.23", "revision": 2, "sourceVersion": "v2",
              "effectiveAt": "2026-11-12T00:00:00Z"}
    b["current"]["orders"] = [second, first, deepcopy(second)]
    assert calculate_contribution(b)["current"]["values"]["refund_total"] == D("37.23")
    second["refundTotal"] = "38"
    with pytest.raises(HubError, match="SOURCE_VERSION_CONFLICT"):
        calculate_contribution(b)


def test_optional_ads_single_subtraction():
    b = finance()
    assert "ad_spend" not in calculate_contribution(b)["current"]["values"]
    b["query"]["includeAdvertising"] = True
    a = ads()
    a["current"]["rows"] = [a["current"]["rows"][0]]
    a["current"]["rows"][0]["spendCents"] = 2000
    b["advertising"] = a
    assert calculate_contribution(b)["current"]["values"]["contribution_after_ads"] == D("30")
    b["advertising"] = None
    w = calculate_contribution(b)["current"]["values"]
    assert w["contribution_before_ads"] == D("50") and w["contribution_after_ads"] is None


def test_signed_comparison_conserves():
    b = comparison(finance())
    b["baseline"]["orders"][0]["refundTotal"] = "0"
    w = calculate_contribution(b)
    assert w["baseline"]["values"]["contribution_before_ads"] == D("60")
    assert w["delta"]["contribution_before_ads"] == D("-10")
    assert w["impacts"]["refund_total"] == D("-10")
    assert sum(w["impacts"].values()) == D("-10")
    b["baseline"]["feePolicyRef"] = "different"
    assert not calculate_contribution(b)["delta"]


@pytest.mark.parametrize("bad", ["-1", "NaN", "1e2", 1.2, "01"])
def test_bad_amounts_rejected(bad):
    b = finance()
    b["current"]["orders"][0]["cogs"] = bad
    with pytest.raises((HubError, ValidationError)):
        calculate_contribution(b)


def test_empty_requires_complete_scope_and_negative_contribution_legal():
    b = finance()
    b["current"]["orders"] = []
    assert calculate_contribution(b)["current"]["values"]["contribution_before_ads"] == D(0)
    b["current"]["coverage"] = "UNAVAILABLE"
    assert calculate_contribution(b)["current"]["quality"] == "UNAVAILABLE"
    b = finance()
    b["current"]["orders"][0]["cogs"] = "200"
    assert calculate_contribution(b)["current"]["values"]["contribution_before_ads"] == D("-120")


def test_optional_ads_comparison_conserves_both_periods():
    b = comparison(finance())
    b["query"]["includeAdvertising"] = True
    b["baseline"]["orders"][0]["refundTotal"] = "0"
    a = comparison(ads())
    a["current"]["rows"] = [a["current"]["rows"][0]]
    a["baseline"]["rows"] = [a["baseline"]["rows"][0]]
    a["current"]["rows"][0]["spendCents"] = 2000
    a["baseline"]["rows"][0]["spendCents"] = 1000
    b["advertising"] = a
    w = calculate_contribution(b)
    assert w["current"]["values"]["contribution_after_ads"] == D(30)
    assert w["baseline"]["values"]["contribution_after_ads"] == D(50)
    assert w["delta"]["contribution_after_ads"] == D(-20)
    assert sum(w["impacts"].values()) == D(-20)
    b["advertising"]["baseline"]["coverage"] = "PARTIAL"
    w = calculate_contribution(b)
    assert w["delta"]["contribution_after_ads"] is None
    assert w["delta"]["contribution_before_ads"] == D(-10)


def test_unverified_fee_inclusion_cannot_double_subtract():
    b = finance()
    b["current"]["feeDefinition"] = None
    w = calculate_contribution(b)["current"]
    assert w["values"]["contribution_before_ads"] is None
    assert w["values"]["known_contribution_before_ads"] == D(100)
    assert any(g["requirementId"] == "fin.fee_definition" for g in w["gaps"])


def test_provisional_and_non_applicable_confirmation_are_explicit():
    b = finance()
    b["current"]["orders"][0]["componentState"]["cogs"]["confirmation"] = "PROVISIONAL"
    w = calculate_contribution(b)["current"]
    assert w["quality"] == "COMPLETE" and w["confirmation"] == "PROVISIONAL"
    b = finance()
    row = b["current"]["orders"][0]
    row["componentState"]["cogsReversal"].update(confirmation="NOT_APPLICABLE")
    with pytest.raises(ValidationError):
        calculate_contribution(b)
    row["componentState"]["cogsReversal"].update(applicability="NOT_APPLICABLE", reasonCode="NO_FINANCIAL_REVERSAL")
    assert calculate_contribution(b)["current"]["confirmation"] == "CONFIRMED"
