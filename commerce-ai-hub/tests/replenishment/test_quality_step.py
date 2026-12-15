"""T4 质量步骤：硬证据（质检次品）与软证据（客诉）各算各的。"""

from decimal import Decimal

from commerce_hub.contracts.common import ErrorCode
from commerce_hub.modules.domain.quality.classifier import classify_text
from commerce_hub.modules.domain.quality.step import defect_rate, quality_rate


def test_defect_rate_from_inbound_counts():
    rate, gap = defect_rate(defective=26, inspected=200)
    assert rate == Decimal("0.13")
    assert gap is None


def test_defect_rate_is_null_when_nothing_inspected():
    rate, gap = defect_rate(defective=0, inspected=0)
    assert rate is None
    assert gap is ErrorCode.IMMATURE_COHORT


def test_defect_rate_is_null_below_min_cohort():
    rate, gap = defect_rate(defective=1, inspected=10, min_inspected=20)
    assert rate is None
    assert gap is ErrorCode.IMMATURE_COHORT


def test_quality_rate_dedupes_repeated_complaints():
    rate, gap = quality_rate(
        complaint_orders=["A", "B", "A"],
        matured_orders=["A", "B", "C", "D"],
        min_cohort=4,
    )
    assert rate == Decimal("0.5")
    assert gap is None


def test_quality_rate_returns_none_for_immature_cohort():
    rate, gap = quality_rate(complaint_orders=["A"], matured_orders=["A"], min_cohort=20)
    assert rate is None
    assert gap is ErrorCode.IMMATURE_COHORT


def test_quality_rate_ignores_complaints_outside_the_cohort():
    rate, _ = quality_rate(complaint_orders=["Z"], matured_orders=["A", "B"], min_cohort=2)
    assert rate == Decimal("0")


def test_classifier_maps_chinese_quality_keywords():
    assert classify_text("面料破损有洞") == "QUALITY"
    assert classify_text("收到就发霉了") == "QUALITY"


def test_classifier_maps_english_quality_keywords():
    assert classify_text("broken zipper, damaged seam") == "QUALITY"


def test_classifier_separates_logistics():
    assert classify_text("物流太慢，一直没收到") == "LOGISTICS"


def test_classifier_returns_unknown_for_neutral_text():
    assert classify_text("还行，一般般") == "UNKNOWN"
