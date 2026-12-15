"""报告视图：前端只读这一份结构。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from commerce_hub.contracts.common import (
    DataStatus,
    DecisionCode,
    ErrorCode,
    IntentCode,
    Money,
    Qty,
    Ratio,
    SnapshotMode,
)


class EvidenceView(BaseModel):
    id: str
    source: str
    endpoint: str | None = None
    asOf: datetime | None = None
    hash: str | None = None
    note: str | None = None


class MetricView(BaseModel):
    code: str
    label: str
    value: Qty | None = None
    unit: str = "件"
    ruleVersion: str
    evidenceIds: list[str] = Field(default_factory=list)
    status: Literal["OK", "ESTIMATED", "UNAVAILABLE"] = "OK"


class DailyRowView(BaseModel):
    day: int
    inflow: Qty
    demand: Qty
    balance: Qty
    isShortage: bool = False


class QualityView(BaseModel):
    rate: Ratio | None = None
    complaints: int | None = None
    matured: int | None = None
    threshold: Ratio
    blocked: bool = False
    gap: ErrorCode | None = None
    defectRate: Ratio | None = None
    inspected: int | None = None
    defective: int | None = None
    classifier: str = "rules"


class ClaimView(BaseModel):
    text: str
    kind: Literal["METRIC", "RULE", "RISK"]
    metricCode: str | None = None
    evidenceIds: list[str] = Field(default_factory=list)


class GapView(BaseModel):
    code: ErrorCode
    required: bool = True
    detail: str | None = None
    ownerSystem: str | None = None


class ActionView(BaseModel):
    eligible: bool = False
    blocked: bool = False
    blockReasons: list[ErrorCode] = Field(default_factory=list)
    draftQuantity: Qty | None = None
    draftAmount: Money | None = None
    currency: str = "CNY"
    decision: DecisionCode = DecisionCode.BLOCKED


class ModelView(BaseModel):
    provider: str = "mock"
    degraded: bool = False
    logicalCalls: int = 0
    stopReason: str | None = None


class ReviewView(BaseModel):
    status: str = "RULES_ONLY"
    note: str | None = None


class PlatformAdviceView(BaseModel):
    suggestedQty: Qty | None = None
    recommendationNo: str | None = None
    diffReason: str | None = None


class PurchaseDraftView(BaseModel):
    orderSn: str | None = None
    poId: int | None = None
    status: str | None = None
    approvalNo: str | None = None


class ErpView(BaseModel):
    baseUrl: str
    snapshotMode: SnapshotMode = SnapshotMode.FIXTURE
    dataAsOf: datetime | None = None
    platformAdvice: PlatformAdviceView | None = None
    purchaseDraft: PurchaseDraftView | None = None


class DomainResultView(BaseModel):
    skuId: str
    intent: IntentCode
    dataStatus: DataStatus
    metrics: list[MetricView] = Field(default_factory=list)
    daily: list[DailyRowView] = Field(default_factory=list)
    quality: QualityView | None = None
    claims: list[ClaimView] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    gaps: list[GapView] = Field(default_factory=list)
    action: ActionView
    evidence: list[EvidenceView] = Field(default_factory=list)
    model: ModelView = Field(default_factory=ModelView)
    review: ReviewView = Field(default_factory=ReviewView)
    erp: ErpView | None = None
    view: str = "READY"
    inputFields: list[dict] = Field(default_factory=list)
    manualInputAudit: dict | None = None


class ReportViewEnvelope(BaseModel):
    """GET /analyses/{id}/report 的返回体。"""

    analysisId: str
    taskId: str | None = None
    state: str
    result: DomainResultView | None = None
    error: str | None = None
    trace: dict | None = None
