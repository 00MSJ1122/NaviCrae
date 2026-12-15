from decimal import Decimal
from types import SimpleNamespace

import pytest

from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient, _dec_or_none
from commerce_hub.modules.integrations.adapters.replenishment.erp_snapshot_reader import ErpSnapshotReader
from commerce_hub.modules.domain.scenarios.replenishment.evaluator import evaluate_quality
from tests.replenishment.test_erp_snapshot_reader import StubClient


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows,inspected,defective",
    [
        ([{"sku": "A", "inspected_qty": 10}], 10, None),
        ([{"sku": "A", "defective_qty": 0}], None, 0),
        ([{"sku": "A", "inspected_qty": 10, "defective_qty": 0}], 10, 0),
        ([{"sku": "A", "inspected_qty": "broken", "defective_qty": 0}], None, 0),
        ([], None, None),
        ([{"inspected_qty": 100, "defective_qty": 0}], None, None),
        ([{"item_list": [{"sku": "A"}, {"sku": "B"}], "inspected_qty": 100, "defective_qty": 0}], None, None),
        ([{"sku": "A", "inspected_qty": 10, "defective_qty": 0}, {"sku": "A", "inspected_qty": 5}], 15, None),
    ],
)
async def test_quality_keeps_unknown_and_explicit_zero_separate(rows, inspected, defective):
    async def get_rows(*args):
        return rows, False

    client = SimpleNamespace(_get_all_capped=get_rows)
    result = await ErpClient.inbound_quality(client, "A", "2026-09-30")
    assert result["inspected"] == inspected
    assert result["defective"] == defective


@pytest.mark.asyncio
async def test_missing_inventory_remains_available_for_manual_completion():
    from commerce_hub.foundation.replenishment_errors import DomainGap
    from commerce_hub.contracts.common import ErrorCode

    class Missing(StubClient):
        async def balances(self, sku):
            raise DomainGap(ErrorCode.MISSING_INVENTORY)

    reader = ErpSnapshotReader(Missing(), ("A",), "2026-09-30")
    await reader.warm()
    snap = reader.load("A")
    assert snap.available is None
    assert "available" in snap.to_case_input()["inputGaps"]


def test_partial_quality_cohort_is_unknown_not_zero():
    gate = evaluate_quality({"maturedOrders": 50})
    assert gate.matured == 50 and gate.complaints is None and gate.rate is None
    zero = evaluate_quality({"maturedOrders": 50, "qualityComplaints": 0})
    assert zero.rate == Decimal(0)
    assert _dec_or_none("NaN") is None and _dec_or_none("broken") is None


def test_submission_comparison_accepts_equivalent_numbers_but_not_unknown_zero():
    from commerce_hub.modules.integrations.replenishment_preflight import legacy_facts

    assert legacy_facts({"moq": 48, "pack": "24.00"}) == legacy_facts({"moq": "48", "pack": 24})
    assert legacy_facts({"available": None}) != legacy_facts({"available": 0})
