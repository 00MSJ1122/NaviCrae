"""补货评估入口：金标用例与 Handler 都走这里。

输入形状与 dev-cases.json 的 input 一致，便于用同一份金标回归。
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

from commerce_hub.contracts.common import DataStatus, DecisionCode, ErrorCode
from commerce_hub.foundation.replenishment_errors import DomainGap
from commerce_hub.modules.domain.metrics.replenishment import (
    available_from_buckets,
    net_gap,
    normalize_available,
    order_quantity,
    resolves_early_shortage,
)
from commerce_hub.modules.domain.rules.replenishment import ActionDecision, decide_action

QUALITY_MIN_COHORT_DEFAULT = 20
QUALITY_THRESHOLD_DEFAULT = Decimal("0.05")


@dataclass(frozen=True)
class GapInfo:
    code: ErrorCode
    required: bool = True
    detail: str | None = None
    owner_system: str | None = None


@dataclass(frozen=True)
class QualityGate:
    rate: Decimal | None = None
    complaints: int | None = None
    matured: int | None = None
    threshold: Decimal = QUALITY_THRESHOLD_DEFAULT
    blocked: bool = False
    gap: ErrorCode | None = None
    defect_rate: Decimal | None = None
    inspected: int | None = None
    defective: int | None = None
    classifier: str = "rules"


@dataclass(frozen=True)
class Evaluation:
    data_status: DataStatus
    available: Decimal | None
    net_gap: Decimal | None
    order_quantity: Decimal | None
    quality: QualityGate
    gaps: tuple[GapInfo, ...]
    action: ActionDecision
    resolves_early_shortage: bool | None
    destination_day: int | None = None

    # 金标字段名（camelCase）直接可用，测试与报告都按这个名字取
    @property
    def netGap(self) -> Decimal | None:  # noqa: N802
        return self.net_gap

    @property
    def orderQuantity(self) -> Decimal | None:  # noqa: N802
        return self.order_quantity

    @property
    def qualityRate(self) -> Decimal | None:  # noqa: N802
        return self.quality.rate

    @property
    def may_suggest_action(self) -> bool:
        return self.action.eligible


def _dec(value: object) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _quality_gate(raw: Mapping | None) -> tuple[QualityGate, GapInfo | None]:
    block = dict(raw or {})
    threshold = _dec(block.get("threshold", QUALITY_THRESHOLD_DEFAULT))
    if not block:
        # 没有客诉口径（如实盘未接入成熟订单/投诉源）：不设门禁，也不编造 0
        return QualityGate(
            rate=None,
            complaints=None,
            matured=None,
            threshold=threshold,
            blocked=False,
            gap=None,
        ), None

    def count(value):
        from commerce_hub.modules.domain.replenishment_inputs import input_state

        return int(Decimal(str(value))) if input_state("inspected", value) == "READY" else None

    matured = count(block.get("maturedOrders"))
    complaints = count(block.get("qualityComplaints"))
    min_cohort = count(block.get("minCohort", QUALITY_MIN_COHORT_DEFAULT))

    gate = QualityGate(
        rate=None,
        complaints=complaints,
        matured=matured,
        threshold=threshold,
        blocked=False,
        gap=None,
    )
    if matured is None or complaints is None or min_cohort is None:
        return replace(gate, gap=ErrorCode.METRIC_NOT_READY), GapInfo(
            code=ErrorCode.METRIC_NOT_READY, detail="质量样本或投诉数量未知，请人工补齐"
        )
    if matured < min_cohort:
        return replace(gate, gap=ErrorCode.IMMATURE_COHORT), GapInfo(
            code=ErrorCode.IMMATURE_COHORT, required=True, detail=f"{matured}<{min_cohort}"
        )

    rate = (Decimal(complaints) / Decimal(matured)) if matured else None
    if rate is None:
        return replace(gate, gap=ErrorCode.IMMATURE_COHORT), GapInfo(
            code=ErrorCode.IMMATURE_COHORT, required=True, detail="matured=0"
        )
    blocked = rate > threshold
    return replace(gate, rate=rate, blocked=blocked), None


def _denied(quality: QualityGate) -> Evaluation:
    return Evaluation(
        data_status=DataStatus.DENIED,
        available=None,
        net_gap=None,
        order_quantity=None,
        quality=quality,
        gaps=(GapInfo(code=ErrorCode.SCOPE_DENIED, required=True, detail="scope", owner_system="IAM"),),
        action=ActionDecision(eligible=False, blocked=True, reasons=(), decision=DecisionCode.BLOCKED),
        resolves_early_shortage=None,
    )


def evaluate_quality(raw: Mapping | None) -> QualityGate:
    """质量步骤单独可缓存：与 evaluate 内部用的是同一套门禁。"""
    gate, _gap = _quality_gate(raw)
    return gate


def evaluate(inp: Mapping) -> Evaluation:
    """纯函数：给定输入返回评估结果，任何缺口都以 gaps 表达，不抛异常给调用方。"""
    quality, quality_gap = _quality_gate(inp.get("quality"))
    if inp.get("qualityBlocked"):
        quality = replace(quality, blocked=True)

    if not inp.get("scopeAllowed", True):
        return _denied(quality)

    gaps: list[GapInfo] = []
    status = DataStatus.READY
    input_gaps = list(inp.get("inputGaps") or [])
    for field in input_gaps:
        gaps.append(GapInfo(code=ErrorCode.METRIC_NOT_READY, detail=field, owner_system="PLATFORM"))
    if input_gaps:
        status = DataStatus.MISSING
    if quality_gap is not None:
        gaps.append(quality_gap)
        status = DataStatus.MISSING

    available: Decimal | None = None
    buckets = inp.get("inventoryBuckets")
    try:
        available = available_from_buckets(buckets) if buckets else normalize_available(inp.get("available"))
    except DomainGap as gap:
        gaps.append(
            GapInfo(
                code=gap.code,
                required=gap.required,
                detail=gap.detail,
                owner_system=gap.owner_system,
            )
        )
        status = DataStatus.INVALID if gap.code is ErrorCode.INVALID_INVENTORY else DataStatus.MISSING

    gap_value: Decimal | None = None
    quantity: Decimal | None = None
    if inp.get("existingSupply") is None and not input_gaps:
        gaps.append(GapInfo(code=ErrorCode.METRIC_NOT_READY, detail="existingSupply", owner_system="PLATFORM"))
        status = DataStatus.MISSING
    if available is not None and inp.get("target") is not None and not input_gaps and inp.get("existingSupply") is not None:
        gap_value = net_gap(inp["target"], available, inp["existingSupply"])
        try:
            quantity = order_quantity(gap_value, inp.get("moq"), inp.get("pack"))
        except DomainGap as gap:
            gaps.append(
                GapInfo(
                    code=gap.code,
                    required=gap.required,
                    detail=gap.detail,
                    owner_system=gap.owner_system,
                )
            )
            quantity = None
            if status is DataStatus.READY:
                status = DataStatus.MISSING

    shortage = inp.get("firstShortageDay")
    arrival = inp.get("arrivalDay")
    resolves = (
        resolves_early_shortage(arrival, shortage) if arrival is not None and shortage is not None else None
    )

    action = decide_action(
        quantity=quantity if quantity is not None else Decimal("0"),
        data_ready=status is DataStatus.READY,
        quality_blocked=quality.blocked,
    )

    return Evaluation(
        data_status=status,
        available=available,
        net_gap=gap_value,
        order_quantity=quantity,
        quality=quality,
        gaps=tuple(gaps),
        action=action,
        resolves_early_shortage=resolves,
        destination_day=arrival,
    )
