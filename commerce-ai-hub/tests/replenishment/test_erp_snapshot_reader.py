"""T6c：ERP 实盘快照源（不联网，用桩客户端）。"""

from __future__ import annotations

from decimal import Decimal

import pytest

from commerce_hub.modules.domain.scenarios.replenishment.evaluator import evaluate
from commerce_hub.modules.integrations.adapters.replenishment.erp_snapshot_reader import ErpSnapshotReader
from commerce_hub.modules.integrations.adapters.replenishment.fixture_source import canonical_hash


class StubClient:
    def __init__(self, available="66", pending="72", inspected=0, defective=0) -> None:
        self.available = available
        self.pending = pending
        self.inspected = inspected
        self.defective = defective
        self.calls: list[str] = []

    async def products(self, sku: str) -> dict:
        self.calls.append("products")
        return {
            "sku": sku,
            "moq": 48,
            "pack": 24,
            "lead_days": 14,
            "unit_cost": Decimal("68.0"),
            "supplier_name": "杭州青缇针织有限公司",
            "warehouse": None,
        }

    async def balances(self, sku: str) -> dict:
        self.calls.append("balances")
        return {"stock": Decimal(self.available), "available": Decimal(self.available)}

    async def open_purchases(
        self,
        sku: str,
        as_of: str | None = None,
        created_before: str | None = None,
    ) -> dict:
        self.calls.append(f"purchase-orders:{as_of}")
        return {"pending_qty": Decimal(self.pending), "arrivals": ["2026-10-08 09:00:00"]}

    async def replenishment(self, sku: str) -> dict:
        self.calls.append("replenishment")
        return {
            "daily_sales": Decimal("10.0"),
            "safety_days": 7,
            "platform_lead_days": 30,
            "platform_moq": 20,
            "suggested_qty": Decimal("60"),
        }

    async def inbound_quality(self, sku: str, as_of: str | None = None) -> dict:
        self.calls.append("inbound-orders")
        return {"inspected": self.inspected, "defective": self.defective, "truncated": False}


async def test_warm_builds_snapshot_from_erp_fields():
    reader = ErpSnapshotReader(StubClient(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    ref = await reader.warm()

    snapshot = reader.load("SKT-AT-NV-M")
    assert snapshot.available == Decimal("66")
    assert snapshot.existing_supply == Decimal("72")
    assert snapshot.daily_demand == Decimal("10.0")
    assert snapshot.lead_days == 14  # 用主档交期，不用平台看板的 30
    assert snapshot.safety_days == 7
    assert snapshot.target == Decimal("210")
    assert snapshot.moq == Decimal("48")
    assert snapshot.pack == Decimal("24")
    assert snapshot.unit_cost == Decimal("68.0")
    assert snapshot.arrival_day == 8  # 2026-10-08 减 2026-09-30
    assert snapshot.quality == {}
    assert ref.mode.value == "LIVE"
    assert ref.as_of is not None and ref.as_of.date().isoformat() == "2026-09-30"
    assert reader.list_skus() == ["SKT-AT-NV-M"]


async def test_warm_passes_as_of_to_windowed_queries():
    client = StubClient()
    reader = ErpSnapshotReader(client, skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    await reader.warm()
    assert "purchase-orders:2026-09-30" in client.calls


async def test_warm_is_deterministic_for_same_data():
    first = ErpSnapshotReader(StubClient(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    second = ErpSnapshotReader(StubClient(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    assert (await first.warm()).manifest_hash == (await second.warm()).manifest_hash
    assert (await first.warm()).manifest_hash == canonical_hash(first.payload)


async def test_gold_numbers_flow_through_the_evaluator():
    reader = ErpSnapshotReader(StubClient(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    await reader.warm()
    snapshot = reader.load("SKT-AT-NV-M")

    evaluation = evaluate(snapshot.to_case_input())
    assert evaluation.available == Decimal("66")
    assert evaluation.net_gap == Decimal("72")  # 210 - 66 - 72 在途
    assert evaluation.order_quantity == Decimal("72")  # 48 MOQ、24 箱规
    assert evaluation.action.eligible is True
    assert evaluation.quality.blocked is False  # 客诉口径未接入 → 不设门禁
    assert evaluation.quality.rate is None


async def test_warm_carries_defect_stats_for_the_quality_view():
    reader = ErpSnapshotReader(
        StubClient(inspected=200, defective=10), skus=("SKT-AT-NV-M",), as_of="2026-09-30"
    )
    await reader.warm()
    snapshot = reader.load("SKT-AT-NV-M")
    assert snapshot.extra["defect"] == {"inspected": 200, "defective": 10, "truncated": False}
    assert snapshot.quality == {}  # 次品率是硬证据，客诉口径仍然留空


async def test_pack_zero_stays_unknown_and_requires_manual_completion():
    class ZeroPack(StubClient):
        async def products(self, sku: str) -> dict:
            data = await super().products(sku)
            data["pack"] = 0
            return data

    reader = ErpSnapshotReader(ZeroPack(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    await reader.warm()
    snapshot = reader.load("SKT-AT-NV-M")
    assert snapshot.pack is None
    assert evaluate(snapshot.to_case_input()).action.blocked


async def test_pack_missing_stays_unknown_and_requires_manual_completion():
    class NoPack(StubClient):
        async def products(self, sku: str) -> dict:
            data = await super().products(sku)
            data["pack"] = None
            return data

    reader = ErpSnapshotReader(NoPack(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    await reader.warm()
    snapshot = reader.load("SKT-AT-NV-M")
    assert snapshot.pack is None
    assert evaluate(snapshot.to_case_input()).action.blocked


async def test_all_five_missing_inputs_stay_unknown():
    class Missing(StubClient):
        async def products(self, sku):
            return {**await super().products(sku), "pack": None, "lead_days": None}

        async def replenishment(self, sku):
            return {}

        async def open_purchases(self, *args, **kwargs):
            return {"pending_qty": None}

    reader = ErpSnapshotReader(Missing(), skus=("X",), as_of="2026-09-30")
    await reader.warm()
    snapshot = reader.load("X")
    assert snapshot.pack is None and snapshot.daily_demand is None
    assert snapshot.safety_days is None and snapshot.lead_days is None and snapshot.existing_supply is None
    assert snapshot.target is None
    assert set(snapshot.to_case_input()["inputGaps"]) == {
        "pack", "dailyDemand", "safetyDays", "leadDays", "existingSupply"
    }
    result = evaluate(snapshot.to_case_input())
    assert result.data_status.value == "MISSING" and result.order_quantity is None


async def test_explicit_source_zero_is_preserved_for_sales_supply_and_days():
    class Zeros(StubClient):
        async def products(self, sku):
            return {**await super().products(sku), "lead_days": 0}

        async def replenishment(self, sku):
            return {"daily_sales": 0, "safety_days": 0, "platform_lead_days": 99}

        async def open_purchases(self, *args, **kwargs):
            return {"pending_qty": 0}

    reader = ErpSnapshotReader(Zeros(), skus=("X",), as_of="2026-09-30")
    await reader.warm()
    snapshot = reader.load("X")
    assert snapshot.daily_demand == snapshot.existing_supply == snapshot.lead_days == snapshot.safety_days == 0
    assert snapshot.to_case_input()["inputGaps"] == []


async def test_warm_fails_loudly_when_every_sku_breaks():
    class Broken(StubClient):
        async def products(self, sku: str) -> dict:
            raise RuntimeError("erp down")

    reader = ErpSnapshotReader(Broken(), skus=("SKT-AT-NV-M",), as_of="2026-09-30")
    with pytest.raises(Exception) as excinfo:
        await reader.warm()
    assert "ERP 预热失败" in str(excinfo.value)
    assert reader.warm_error and "erp down" in reader.warm_error


pytestmark = pytest.mark.asyncio
