"""动作契约：建议、审批、执行回执。"""

from datetime import datetime

from pydantic import BaseModel, Field

from commerce_hub.contracts.common import DecisionCode, Money, Qty


class ActionPlanView(BaseModel):
    planId: str
    analysisId: str
    sku: str
    supplierName: str
    warehouseName: str
    quantity: Qty
    unitPrice: Money
    currency: str = "CNY"
    amount: Money
    plannedArrival: datetime | None = None
    decision: DecisionCode = DecisionCode.CREATE_PURCHASE_DRAFT
    snapshotHash: str
    parametersHash: str


class ProposalView(BaseModel):
    id: str
    analysisId: str
    sku: str
    state: str
    version: int = 1
    quantity: Qty
    amount: Money
    currency: str = "CNY"
    supplierName: str
    warehouseName: str
    plannedArrival: datetime | None = None
    snapshotHash: str
    parametersHash: str
    confirmedBy: str | None = None
    approvedBy: str | None = None
    createdAt: datetime
    expiresAt: datetime | None = None


class ApprovalView(BaseModel):
    proposalId: str
    approver: str
    decision: str
    note: str | None = None
    at: datetime


class ExecutionView(BaseModel):
    executionKey: str
    state: str
    idempotent: bool = False
    planId: int | None = None
    planNo: str | None = None
    orderSn: str | None = None
    poId: int | None = None
    erpStatus: str | None = None
    approvalNo: str | None = None
    error: str | None = None
    at: datetime | None = None
    steps: list[str] = Field(default_factory=list)
