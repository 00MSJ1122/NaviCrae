"""Normalized monetary facts. No order amount/current product cost substitutions."""
from typing import Literal
from pydantic import Field, model_validator
from commerce_hub.contracts.performance import StrictModel, FinanceCaptureQuery

COMPONENTS = ("paidExTax", "refundTotal", "platformFee", "fulfillmentCost", "cogs", "cogsReversal")


class ComponentState(StrictModel):
    coverage: Literal["COMPLETE", "PARTIAL", "UNAVAILABLE"]
    confirmation: Literal["CONFIRMED", "PROVISIONAL", "NOT_APPLICABLE"]
    applicability: Literal["APPLICABLE", "NOT_APPLICABLE", "UNKNOWN"]
    evidenceRef: str = Field(min_length=1, max_length=256)
    reasonCode: str | None = None

    @model_validator(mode="after")
    def applicable_reason(self):
        if self.applicability == "NOT_APPLICABLE" and not self.reasonCode:
            raise ValueError("approved non-applicability reason required")
        if (self.confirmation == "NOT_APPLICABLE") != (self.applicability == "NOT_APPLICABLE"):
            raise ValueError("non-applicability must agree with confirmation")
        return self


class FinanceOrder(StrictModel):
    storeId: str
    orderId: str
    paidAt: str
    currency: Literal["USD", "CNY"]
    sourceRecordKey: str
    sourceVersion: str
    revision: int = Field(ge=1)
    effectiveAt: str
    paidExTax: str | None
    refundTotal: str | None
    platformFee: str | None
    fulfillmentCost: str | None
    cogs: str | None
    cogsReversal: str | None
    componentState: dict[str, ComponentState]
    feePolicyRef: str
    rowEvidenceRef: str

    @model_validator(mode="after")
    def exact_components(self):
        if set(self.componentState) != set(COMPONENTS):
            raise ValueError("all component states required")
        return self


class FeeDefinition(StrictModel):
    version: str = Field(min_length=1, max_length=128)
    evidenceRef: str = Field(min_length=1, max_length=256)
    paidExTaxBeforeRefund: Literal[True]
    mutuallyExclusiveFees: Literal[True]
    cogsExcludesFulfillment: Literal[True]
    financialReversalConfirmed: Literal[True]


class FinancePeriod(StrictModel):
    coverage: Literal["COMPLETE", "PARTIAL", "UNAVAILABLE"]
    cohortDefinition: Literal["CONFIRMED_PAID_AT"]
    feePolicyRef: str
    orders: list[FinanceOrder] = Field(max_length=5000)
    feeDefinition: FeeDefinition | None = None


class FinanceBundle(StrictModel):
    query: FinanceCaptureQuery
    current: FinancePeriod
    baseline: FinancePeriod | None
    advertising: dict | None = None
