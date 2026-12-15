"""报告门禁：五条硬规则，缺一条就降级而不是发出去。"""

from __future__ import annotations

from commerce_hub.contracts.common import DataStatus
from commerce_hub.contracts.result import DomainResultView

GATE_RULES = (
    "指标齐全",
    "引用闭包",
    "阻断一致",
    "限制非空",
    "降级标注",
)


def check(result: DomainResultView) -> list[str]:
    problems: list[str] = []

    if result.dataStatus is DataStatus.READY and not result.metrics:
        problems.append("METRIC_NOT_READY: READY 报告必须有可展示的指标")

    evidence_ids = {item.id for item in result.evidence}
    for claim in result.claims:
        if claim.evidenceIds and not set(claim.evidenceIds) <= evidence_ids:
            problems.append(f"引用闭包: {claim.text[:20]} 引用了不存在的证据")
            break

    if result.action.blocked and not result.gaps and not (result.quality and result.quality.blocked):
        problems.append("阻断一致: 动作被阻断但没有给出原因")

    if result.dataStatus is DataStatus.READY and not result.limitations:
        problems.append("限制非空: READY 报告必须写明数据限制")

    if result.model.degraded and not any("降级" in item or "AI" in item for item in result.limitations):
        problems.append("降级标注: 模型降级必须在限制里写明")

    return problems
