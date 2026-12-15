"""补货 Handler：绑快照 → 读数据 → 判意图 → 缺口就阻断 → 算指标 → 质量 → 定动作 → 请模型解释。"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

from commerce_hub.contracts.replenishment import AnalysisRequest
from commerce_hub.contracts.common import (
    DataStatus,
    DecisionCode,
    ErrorCode,
    ReportView,
    SnapshotMode,
)
from commerce_hub.contracts.result import (
    ActionView,
    ClaimView,
    DailyRowView,
    DomainResultView,
    ErpView,
    EvidenceView,
    GapView,
    MetricView,
    ModelView,
    PurchaseDraftView,
    QualityView,
    ReviewView,
)
from commerce_hub.foundation.replenishment_errors import AppError
from commerce_hub.modules.domain.scenarios.replenishment.rule_gate import check as gate_check
from commerce_hub.modules.domain.scenarios.replenishment.trace import Trace
from commerce_hub.modules.domain.metrics.replenishment import (
    RULES_VERSION,
    amount_of,
    first_shortage_day,
    project_daily,
)
from commerce_hub.modules.domain.replenishment_ports import SkuSnapshot, SnapshotRef
from commerce_hub.modules.domain.replenishment_inputs import input_fields
from commerce_hub.modules.domain.scenarios.replenishment.evaluator import (
    Evaluation,
    QualityGate,
    evaluate,
    evaluate_quality,
)
from commerce_hub.modules.domain.scenarios.replenishment.intents import route_intent

EVIDENCE_IDS = ("ev_available", "ev_net_gap", "ev_order_quantity", "ev_quality")


class ReplenishmentRules:
    def __init__(
        self,
        *,
        source: Any,
        runner: Any,
        settings: Any,
    ) -> None:
        self._source = source
        self._runner = runner
        self._settings = settings

    async def evaluate(
        self,
        request: AnalysisRequest,
        trace: Trace,
        on_stage: Callable[[str], None] | None = None,
    ) -> DomainResultView:
        def stage(name: str) -> None:
            trace.stage(name)
            if on_stage is not None:
                on_stage(name)

        stage("SNAPSHOT")
        ref = self._source.bind()
        stage("READ")
        snap = self._source.load(request.skuId)

        stage("INTENT")
        intent = route_intent(request.question, request.intent)

        stage("METRICS")
        daily = self._project(snap)
        case_input = snap.to_case_input()
        case_input["firstShortageDay"] = first_shortage_day(daily) if daily else snap.first_shortage_day
        evaluation = evaluate(case_input)
        hit_eval = False
        if not hit_eval:
            trace.metric_runs += 1

        stage("QUALITY")
        quality_gate = evaluate_quality(snap.quality)
        if snap.extra.get("qualityBlocked"):
            from dataclasses import replace

            quality_gate = replace(quality_gate, blocked=True)
        hit_quality = False
        if not hit_quality:
            trace.quality_runs += 1
        stage("ACTION")
        return self.build_result(snap, ref, intent, daily, evaluation, quality_gate)

    def build_result(self, snap, ref, intent, daily, evaluation, quality_gate):
        quality = self._quality_view(snap, quality_gate)

        action = self._action_view(snap, evaluation)
        metrics = self._metrics(snap, evaluation, action, quality)

        limitations = self._limitations(ref, snap)
        evidence = self._evidence(ref, snap)
        claims: list[ClaimView] = []
        model = ModelView(provider="rules", logicalCalls=0)

        result = DomainResultView(
            skuId=snap.sku,
            intent=intent,
            dataStatus=evaluation.data_status,
            metrics=metrics,
            daily=[
                DailyRowView(
                    day=row.day,
                    inflow=row.inflow,
                    demand=row.demand,
                    balance=row.balance,
                    isShortage=row.is_shortage,
                )
                for row in daily
            ],
            quality=quality,
            claims=claims,
            limitations=limitations,
            gaps=[
                GapView(
                    code=gap.code,
                    required=gap.required,
                    detail=gap.detail,
                    ownerSystem=gap.owner_system,
                )
                for gap in evaluation.gaps
            ],
            action=action,
            evidence=evidence,
            model=model,
            review=ReviewView(status="RULES_ONLY"),
            erp=ErpView(
                baseUrl=str(self._settings.ERP_BASE_URL),
                snapshotMode=ref.mode,
                dataAsOf=ref.as_of,
                platformAdvice=None,
                purchaseDraft=PurchaseDraftView(),
            ),
            view=self._view(evaluation, quality_gate, model),
            inputFields=input_fields({
                "stock": snap.extra.get("stock"), "available": snap.available,
                "moq": snap.moq, "unitCost": snap.unit_cost,
                "currency": snap.extra.get("currency") if snap.extra.get("inventoryContext") else "CNY",
                "supplierName": snap.supplier_name, "warehouse": snap.warehouse,
                "inspected": snap.extra.get("defect", {}).get("inspected"),
                "defective": snap.extra.get("defect", {}).get("defective"),
                "pack": snap.pack, "dailyDemand": snap.daily_demand,
                "safetyDays": snap.safety_days, "existingSupply": snap.existing_supply,
                "leadDays": snap.lead_days, "manualInputAudit": snap.extra.get("manualInputAudit", {}),
                "configuredInputs": snap.extra.get("configuredInputs", []),
            }),
            manualInputAudit=snap.extra.get("manualInputAudit"),
        )

        problems = gate_check(result)
        if problems:
            result.review = ReviewView(status="GATE_DEGRADED", note="；".join(problems))
            result.limitations = [*result.limitations, "报告门禁降级：" + "；".join(problems)]
        return result

    # ---------- 纯装配 ----------

    def _project(self, snap: SkuSnapshot) -> list:
        if snap.available is None or snap.daily_demand is None or snap.coverage_days is None:
            return []
        horizon = max(snap.coverage_days + 3, 7)
        return project_daily(
            available=snap.available,
            daily_demand=snap.daily_demand,
            inflows={},
            horizon_days=horizon,
        )

    def _quality_view(self, snap: SkuSnapshot, gate: QualityGate) -> QualityView:
        defect = snap.extra.get("defect") or {}
        inspected = int(defect["inspected"]) if defect.get("inspected") is not None else None
        defective = int(defect["defective"]) if defect.get("defective") is not None else None
        defect_rate = None
        if inspected is not None and inspected > 0 and defective is not None and not defect.get("truncated"):
            defect_rate = Decimal(defective) / Decimal(inspected)
        return QualityView(
            rate=gate.rate,
            complaints=gate.complaints,
            matured=gate.matured,
            threshold=gate.threshold,
            blocked=gate.blocked,
            gap=gate.gap,
            defectRate=defect_rate,
            inspected=inspected,
            defective=defective,
            classifier=gate.classifier,
        )

    def _action_view(self, snap: SkuSnapshot, evaluation: Evaluation) -> ActionView:
        quantity = evaluation.order_quantity
        amount = (
            amount_of(quantity, snap.unit_cost)
            if quantity is not None and snap.unit_cost is not None
            else None
        )
        decision = evaluation.action.decision
        return ActionView(
            eligible=evaluation.action.eligible,
            blocked=evaluation.action.blocked,
            blockReasons=list(evaluation.action.reasons),
            draftQuantity=quantity,
            draftAmount=amount,
            currency=snap.extra.get("currency") or "CNY",
            decision=decision if decision in DecisionCode.__members__.values() else DecisionCode.BLOCKED,
        )

    def _metrics(
        self,
        snap: SkuSnapshot,
        evaluation: Evaluation,
        action: ActionView,
        quality: QualityView,
    ) -> list[MetricView]:
        evidence = {
            "available": ["ev_available"],
            "gap": ["ev_net_gap"],
            "qty": ["ev_order_quantity"],
        }
        rows: list[MetricView] = []

        def add(
            code: str,
            label: str,
            value,
            unit: str,
            ev: list[str],
            status: Literal["OK", "ESTIMATED", "UNAVAILABLE"] = "OK",
        ) -> None:
            if value is None:
                return
            rows.append(
                MetricView(
                    code=code,
                    label=label,
                    value=value,
                    unit=unit,
                    ruleVersion=RULES_VERSION,
                    evidenceIds=ev,
                    status=status,
                )
            )

        add("replenishment.available", "可售量", evaluation.available, "件", evidence["available"])
        add("replenishment.netGap", "净缺口", evaluation.net_gap, "件", evidence["gap"])
        add(
            "replenishment.orderQuantity",
            "建议补货量",
            evaluation.order_quantity,
            "件",
            evidence["qty"],
        )
        add("replenishment.draftAmount", "采购金额", action.draftAmount, action.currency, evidence["qty"])
        add("replenishment.target", "目标库存", snap.target, "件", evidence["available"])
        add("replenishment.existingSupply", "在途供给", snap.existing_supply, "件", evidence["gap"])
        add(
            "replenishment.coverageDays",
            "覆盖天数",
            None if snap.coverage_days is None else Decimal(snap.coverage_days),
            "天",
            evidence["available"],
        )
        add("quality.defectRate", "质检次品率", quality.defectRate, "比率", ["ev_quality"])
        return rows

    def _constraints(self, evaluation: Evaluation, snap: SkuSnapshot) -> list[str]:
        items = [
            f"补货量按整包 {snap.pack} 向上取整" if snap.pack is not None else "箱规待人工补填",
            f"最低起订量 {snap.moq}" if snap.moq is not None else "最低起订量缺失",
            "动作只到采购草稿，不下单、不付款",
        ]
        if evaluation.quality.blocked:
            items.append("质量风险未解除，禁止下单")
        if evaluation.resolves_early_shortage is False:
            items.append("到货晚于首次缺货日，晚到不能消除提前缺货")
        return items

    def _limitations(self, ref: SnapshotRef, snap: SkuSnapshot) -> list[str]:
        items: list[str] = []
        if ref.mode is SnapshotMode.FIXTURE:
            items.append("离线样本数据（SKU-A…G），不是实时 ERP")
        else:
            items.append(f"数据来自 ERP 快照 {ref.snapshot_id}")
        if ref.as_of is not None:
            items.append(f"事实数据截止 {ref.as_of.date().isoformat()}")
        if snap.pack is None or snap.moq is None:
            items.append("缺少箱规或 MOQ，补货量为空")
        from commerce_hub.modules.domain.replenishment_inputs import INPUT_FIELDS

        for key in snap.to_case_input()["inputGaps"]:
            items.append(f"{INPUT_FIELDS[key][0]}缺失或无效，须在平台人工补填后重新计算")
        if audit := snap.extra.get("manualInputAudit"):
            labels = "、".join(INPUT_FIELDS[key][0] for key in audit["values"])
            items.append(f"人工补录：{labels}；填写人 {audit['actorId']}；填写时间 {audit['filledAt']}")
        if not snap.quality:
            items.append("客诉质量口径未接入（无成熟订单/投诉源），本次只做质检与库存门禁")
        if snap.extra.get("defect", {}).get("inspected") is None or snap.extra.get("defect", {}).get("defective") is None:
            items.append("质检受检数量或次品数量未知，请在数据补录中心补齐；未知不代表零次品")
        return items

    def _evidence(self, ref: SnapshotRef, snap: SkuSnapshot) -> list[EvidenceView]:
        source = f"snapshot:{ref.source}"
        return [
            EvidenceView(
                id="ev_available",
                source=source,
                endpoint="stock/balances",
                asOf=ref.as_of,
                hash=ref.snapshot_id,
                note=f"{snap.sku} 可售 {snap.available}",
            ),
            EvidenceView(
                id="ev_net_gap",
                source=source,
                endpoint="purchase-orders",
                asOf=ref.as_of,
                hash=ref.snapshot_id,
                note=f"在途 {snap.existing_supply}，目标 {snap.target}",
            ),
            EvidenceView(
                id="ev_order_quantity",
                source=source,
                endpoint="products",
                asOf=ref.as_of,
                hash=ref.snapshot_id,
                note=f"MOQ {snap.moq}，箱规 {snap.pack}",
            ),
            EvidenceView(
                id="ev_quality",
                source=source,
                endpoint="inbound-orders",
                asOf=ref.as_of,
                hash=ref.snapshot_id,
                note="质检次品与客诉（规则分类）",
            ),
        ]

    def _view(self, evaluation: Evaluation, quality: QualityGate, model: ModelView) -> str:
        if evaluation.data_status is not DataStatus.READY:
            return ReportView.BLOCKED.value
        if quality.blocked:
            return ReportView.QUALITY_BLOCKED.value
        if model.degraded:
            return ReportView.DEGRADED.value
        return ReportView.READY.value


def _noop(_: str) -> None:
    return None


__all__ = ["ReplenishmentRules", "EVIDENCE_IDS", "ErrorCode", "AppError"]
