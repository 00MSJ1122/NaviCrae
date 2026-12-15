"""质量门禁：有口径才判，没口径不编。"""

from __future__ import annotations

from decimal import Decimal

from commerce_hub.modules.domain.scenarios.replenishment.evaluator import (
    evaluate,
    evaluate_quality,
)


def test_absent_quality_source_sets_no_gate():
    gate = evaluate_quality({})
    assert gate.rate is None
    assert gate.blocked is False
    assert gate.gap is None


def test_explicit_small_cohort_still_blocks():
    gate = evaluate_quality({"maturedOrders": 12, "qualityComplaints": 0})
    assert gate.blocked is False
    assert gate.gap is not None
    assert gate.gap.value == "IMMATURE_COHORT"


def test_explicit_cohort_over_threshold_blocks_action():
    gate = evaluate_quality({"maturedOrders": 100, "qualityComplaints": 6})
    assert gate.rate == Decimal("0.06")
    assert gate.blocked is True


def test_absent_quality_does_not_change_the_quantity():
    base = {
        "available": "66",
        "existingSupply": "72",
        "target": "210",
        "moq": "48",
        "pack": "24",
    }
    without = evaluate(base)
    with_empty = evaluate({**base, "quality": {}})
    assert without.order_quantity == with_empty.order_quantity == Decimal("72")
    assert without.data_status.value == "READY"
