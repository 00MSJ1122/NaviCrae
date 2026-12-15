"""质量两步：质检次品率（硬证据）与客诉率（金标口径）。"""

from collections.abc import Iterable
from decimal import Decimal

from commerce_hub.contracts.common import ErrorCode

MIN_INSPECTED_DEFAULT = 20
MIN_COHORT_DEFAULT = 20


def _ratio(numerator: int, denominator: int) -> Decimal:
    return Decimal(numerator) / Decimal(denominator)


def defect_rate(
    *,
    defective: int,
    inspected: int,
    min_inspected: int = MIN_INSPECTED_DEFAULT,
) -> tuple[Decimal | None, ErrorCode | None]:
    """质检次品率 = 次品数 / 受检数；样本不足返回 None 并给缺口，不写 0。"""
    if inspected < min_inspected or inspected <= 0:
        return None, ErrorCode.IMMATURE_COHORT
    return _ratio(defective, inspected), None


def quality_rate(
    *,
    complaint_orders: Iterable[str],
    matured_orders: Iterable[str],
    min_cohort: int = MIN_COHORT_DEFAULT,
) -> tuple[Decimal | None, ErrorCode | None]:
    """金标口径：唯一 QUALITY 投诉订单 / 成熟订单。成熟数不足即 None。"""
    matured = list(dict.fromkeys(matured_orders))
    if len(matured) < min_cohort:
        return None, ErrorCode.IMMATURE_COHORT

    unique_complaints = {order for order in complaint_orders if order in set(matured)}
    return _ratio(len(unique_complaints), len(matured)), None
