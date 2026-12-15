"""T3 金标用例：R01—R10 必须逐条对得上，边界另测。"""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from commerce_hub.contracts.common import DataStatus, ErrorCode
from commerce_hub.modules.domain.metrics.replenishment import (
    available_from_buckets,
    first_shortage_day,
    net_gap,
    order_quantity,
    project_daily,
)
from commerce_hub.modules.domain.scenarios.replenishment.evaluator import evaluate

CASES = json.loads((Path(__file__).parents[1] / "fixtures" / "dev-cases.json").read_text("utf-8"))
R_CASES = [c for c in CASES["cases"] if c["caseId"].startswith("R")]


@pytest.mark.parametrize("case", R_CASES, ids=[c["caseId"] for c in R_CASES])
def test_gold_case(case):
    result = evaluate(case["input"])
    gold = case["goldMetrics"]
    constraints = case["goldConstraints"]

    assert result.data_status.value == case["expectedDataStatus"]

    for key, expected in gold.items():
        actual = getattr(result, key, "MISSING_ATTR")
        if expected is None:
            assert actual is None, f"{case['caseId']} {key} 应为 None"
        else:
            assert actual == Decimal(expected), f"{case['caseId']} {key} 期望 {expected} 实际 {actual}"

    if "maySuggestAction" in constraints:
        assert result.may_suggest_action is constraints["maySuggestAction"], case["caseId"]

    codes = {gap.code for gap in result.gaps}
    if "requiredGap" in constraints:
        assert ErrorCode(constraints["requiredGap"]) in codes, case["caseId"]
    if "error" in constraints:
        assert ErrorCode(constraints["error"]) in codes, case["caseId"]

    if "resolvesEarlyShortage" in constraints:
        assert result.resolves_early_shortage is constraints["resolvesEarlyShortage"], case["caseId"]

    if constraints.get("inventoryBucketsDisjoint"):
        assert result.available == Decimal("55")

    if case["caseId"] == "R10":
        assert result.available is None
        assert result.order_quantity is None


def test_available_comes_from_buckets_not_rerun_subtraction():
    assert available_from_buckets(
        {"stock": "100", "reserved": "30", "frozen": "10", "unsellable": "5"}
    ) == Decimal("55")


def test_net_gap_never_negative():
    assert net_gap(Decimal("60"), Decimal("80"), Decimal("0")) == Decimal("0")
    assert net_gap(Decimal("90"), Decimal("55"), Decimal("20")) == Decimal("15")


def test_order_quantity_rounds_up_to_pack():
    assert order_quantity(Decimal("15"), Decimal("10"), Decimal("10")) == Decimal("20")


def test_order_quantity_rounds_up_when_just_over_a_pack():
    assert order_quantity(Decimal("10.0001"), Decimal("1"), Decimal("10")) == Decimal("20")


def test_order_quantity_respects_moq_floor():
    assert order_quantity(Decimal("15"), Decimal("30"), Decimal("10")) == Decimal("30")


def test_order_quantity_zero_when_gap_is_zero():
    assert order_quantity(Decimal("0"), Decimal("10"), Decimal("10")) == Decimal("0")


def test_order_quantity_rejects_missing_pack():
    from commerce_hub.foundation.replenishment_errors import DomainGap

    with pytest.raises(DomainGap) as exc:
        order_quantity(Decimal("15"), Decimal("10"), Decimal("0"))
    assert exc.value.code is ErrorCode.POLICY_PACK_MISSING


def test_project_daily_marks_first_shortage_with_no_inflow():
    rows = project_daily(
        available=Decimal("66"),
        daily_demand=Decimal("10"),
        inflows={},
        horizon_days=10,
    )
    assert rows[0].balance == Decimal("56")
    assert first_shortage_day(rows) == 7


def test_project_daily_counts_inflow_on_arrival_day():
    rows = project_daily(
        available=Decimal("50"),
        daily_demand=Decimal("10"),
        inflows={5: Decimal("100")},
        horizon_days=10,
    )
    assert first_shortage_day(rows) is None
    assert rows[3].balance == Decimal("10")
    assert rows[4].balance == Decimal("100")


def test_evaluate_flags_quality_block_but_keeps_quantity():
    result = evaluate(
        {
            "scopeAllowed": True,
            "available": "55",
            "existingSupply": "20",
            "target": "90",
            "pack": 10,
            "moq": 10,
            "arrivalDay": 2,
            "firstShortageDay": 3,
            "quality": {
                "maturedOrders": 20,
                "qualityComplaints": 2,
                "threshold": "0.05",
                "minCohort": 20,
            },
        }
    )
    assert result.data_status is DataStatus.READY
    assert result.order_quantity == Decimal("20")
    assert result.quality.blocked is True
    assert result.may_suggest_action is False
