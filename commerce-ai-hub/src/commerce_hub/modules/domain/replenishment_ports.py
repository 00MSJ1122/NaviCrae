"""六个端口：领域只依赖这些协议，换实现不改 Handler。"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from commerce_hub.contracts.common import SnapshotMode


@dataclass(frozen=True)
class SnapshotRef:
    snapshot_id: str
    manifest_hash: str
    as_of: datetime | None
    mode: SnapshotMode
    source: str


@dataclass(frozen=True)
class SkuSnapshot:
    sku: str
    warehouse: str | None
    available: Decimal | None
    existing_supply: Decimal | None
    daily_demand: Decimal | None
    lead_days: int | None
    safety_days: int | None
    moq: Decimal | None
    pack: Decimal | None
    unit_cost: Decimal | None
    supplier_name: str | None
    arrival_day: int | None = None
    first_shortage_day: int | None = None
    quality: dict[str, Any] = field(default_factory=dict)
    buckets: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def target(self) -> Decimal | None:
        """ERP 没有目标库存字段：日均 × (交期 + 安全天数)。"""
        if self.daily_demand is None or self.coverage_days is None:
            return None
        from commerce_hub.modules.domain.metrics.replenishment import whole_pieces
        return whole_pieces(self.daily_demand * Decimal(self.coverage_days))

    @property
    def coverage_days(self) -> int | None:
        if self.lead_days is None or self.safety_days is None:
            return None
        return self.lead_days + self.safety_days

    def to_case_input(self) -> dict[str, Any]:
        """转成评估器输入，形状与 dev-cases.json 一致。"""
        payload: dict[str, Any] = {
            "scopeAllowed": True,
            "available": None if self.available is None else str(self.available),
            "existingSupply": None if self.existing_supply is None else str(self.existing_supply),
            "target": None if self.target is None else str(self.target),
            "pack": None if self.pack is None else str(self.pack),
            "moq": None if self.moq is None else str(self.moq),
            "arrivalDay": self.arrival_day,
            "firstShortageDay": self.first_shortage_day,
            "quality": self.quality,
            "qualityBlocked": bool(self.extra.get("qualityBlocked")),
        }
        from commerce_hub.modules.domain.replenishment_inputs import missing_inputs

        payload["inputGaps"] = [
            field["key"] for field in missing_inputs({
                "available": self.available, "moq": self.moq, "unitCost": self.unit_cost,
                "supplierName": self.supplier_name, "warehouse": self.warehouse,
                "pack": self.pack, "dailyDemand": self.daily_demand,
                "leadDays": self.lead_days, "safetyDays": self.safety_days,
                "existingSupply": self.existing_supply,
            })
        ]
        from commerce_hub.modules.domain.replenishment_inputs import input_state

        if self.extra.get("inventoryContext") and input_state("currency", self.extra.get("currency")) != "READY":
            payload["inputGaps"].append("currency")
        if self.buckets:
            payload["inventoryBuckets"] = self.buckets
        return payload


@runtime_checkable
class SnapshotReader(Protocol):
    def bind(self) -> SnapshotRef: ...

    def list_skus(self) -> list[str]: ...

    def load(self, sku: str) -> SkuSnapshot: ...


@runtime_checkable
class SemanticAnalyzer(Protocol):
    async def explain(self, payload: dict[str, Any]) -> dict[str, Any]: ...


@runtime_checkable
class StepRunner(Protocol):
    async def resolve_or_claim(self, key: str, producer: Any) -> dict[str, Any]: ...


@runtime_checkable
class ModelProvider(Protocol):
    name: str

    async def complete(self, prompt: list[dict[str, str]], schema: dict[str, Any]) -> str: ...


@runtime_checkable
class ActionAdapter(Protocol):
    async def create(self, plan: dict[str, Any], execution_key: str) -> dict[str, Any]: ...

    async def submit(self, receipt: dict[str, Any]) -> dict[str, Any]: ...

    async def reconcile(self, execution_key: str) -> dict[str, Any]: ...

    async def void(self, po_id: int) -> dict[str, Any]: ...
