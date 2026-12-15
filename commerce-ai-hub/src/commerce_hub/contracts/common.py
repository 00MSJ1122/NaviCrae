"""通用类型：数值一律 Decimal，序列化成字符串，禁止 float 进契约。"""

from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import PlainSerializer

_CENT = Decimal("0.01")


def _qty(value: Decimal) -> str:
    """数量：去掉尾随零，绝不用科学计数法。"""
    return format(value.normalize(), "f")


def _money(value: Decimal) -> str:
    """金额：固定两位小数。"""
    return format(value.quantize(_CENT, rounding=ROUND_HALF_UP), "f")


def _ratio(value: Decimal) -> str:
    """比率：去掉尾随零，0.1000 -> 0.1。"""
    return format(value.normalize(), "f")


Qty = Annotated[Decimal, PlainSerializer(_qty, return_type=str)]
Money = Annotated[Decimal, PlainSerializer(_money, return_type=str)]
Ratio = Annotated[Decimal, PlainSerializer(_ratio, return_type=str)]


class ErrorCode(StrEnum):
    """核心错误码，封闭集合；新增必须同步文档与前端文案。"""

    MISSING_INVENTORY = "MISSING_INVENTORY"
    INVALID_INVENTORY = "INVALID_INVENTORY"
    IMMATURE_COHORT = "IMMATURE_COHORT"
    POLICY_PACK_MISSING = "POLICY_PACK_MISSING"
    CAPITAL_CAP_EXCEEDED = "CAPITAL_CAP_EXCEEDED"
    METRIC_NOT_READY = "METRIC_NOT_READY"
    MODEL_OUTPUT_INVALID = "MODEL_OUTPUT_INVALID"
    CONTEXT_LIMIT = "CONTEXT_LIMIT"
    SCOPE_DENIED = "SCOPE_DENIED"
    SNAPSHOT_NOT_FOUND = "SNAPSHOT_NOT_FOUND"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    APPROVER_MUST_DIFFER = "APPROVER_MUST_DIFFER"
    PROPOSAL_STALE = "PROPOSAL_STALE"


class TaskState(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"


class ReportView(StrEnum):
    """报告的五种展示状态，前端据此切换卡片样式。"""

    RUNNING = "RUNNING"
    READY = "READY"
    QUALITY_BLOCKED = "QUALITY_BLOCKED"
    BLOCKED = "BLOCKED"
    DEGRADED = "DEGRADED"


class DataStatus(StrEnum):
    READY = "READY"
    MISSING = "MISSING"
    INVALID = "INVALID"
    DENIED = "DENIED"
    DEGRADED = "DEGRADED"


class IntentCode(StrEnum):
    RQ01 = "RQ-01"
    RQ02 = "RQ-02"
    RQ03 = "RQ-03"
    RQ04 = "RQ-04"
    RQ05 = "RQ-05"
    RQ06 = "RQ-06"
    RQ07 = "RQ-07"
    RQ08 = "RQ-08"
    RQ09 = "RQ-09"


class DecisionCode(StrEnum):
    CREATE_PURCHASE_DRAFT = "CREATE_PURCHASE_DRAFT"
    NO_ACTION = "NO_ACTION"
    BLOCKED = "BLOCKED"


class SnapshotMode(StrEnum):
    LIVE = "LIVE"
    FIXTURE = "FIXTURE"
    DEGRADED = "DEGRADED"


__all__ = [
    "DataStatus",
    "DecisionCode",
    "ErrorCode",
    "IntentCode",
    "Money",
    "Qty",
    "Ratio",
    "ReportView",
    "SnapshotMode",
    "TaskState",
]
