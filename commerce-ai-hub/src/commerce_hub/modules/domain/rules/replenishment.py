"""补货动作判定：能不能动手，与算多少分开。"""

from dataclasses import dataclass
from decimal import Decimal

from commerce_hub.contracts.common import DecisionCode, ErrorCode


@dataclass(frozen=True)
class ActionDecision:
    eligible: bool
    blocked: bool
    reasons: tuple[ErrorCode, ...]
    decision: DecisionCode


def decide_action(
    *,
    quantity: Decimal,
    data_ready: bool,
    quality_blocked: bool = False,
    capital_exceeded: bool = False,
) -> ActionDecision:
    reasons: list[ErrorCode] = []
    if not data_ready:
        reasons.append(ErrorCode.METRIC_NOT_READY)
    if capital_exceeded:
        reasons.append(ErrorCode.CAPITAL_CAP_EXCEEDED)

    if not data_ready or capital_exceeded:
        return ActionDecision(
            eligible=False, blocked=True, reasons=tuple(reasons), decision=DecisionCode.BLOCKED
        )
    if quantity <= 0:
        return ActionDecision(eligible=False, blocked=False, reasons=(), decision=DecisionCode.NO_ACTION)
    if quality_blocked:
        # 质量风险不是数据缺口：不给错误码，由 quality.blocked 驱动界面状态
        return ActionDecision(
            eligible=False, blocked=True, reasons=tuple(reasons), decision=DecisionCode.BLOCKED
        )
    return ActionDecision(
        eligible=True, blocked=False, reasons=(), decision=DecisionCode.CREATE_PURCHASE_DRAFT
    )
