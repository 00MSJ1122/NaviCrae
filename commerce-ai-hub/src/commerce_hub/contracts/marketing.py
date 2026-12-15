"""Click and attributed-order facts; visits and whole-store orders are not aliases."""
from typing import Literal
from pydantic import Field
from commerce_hub.contracts.performance import StrictModel, AdvertisingCaptureQuery


class AdRow(StrictModel):
    storeId: str
    campaignId: str
    businessDate: str
    currency: Literal["USD", "CNY"]
    sourceRecordKey: str
    sourceVersion: str
    revision: int = Field(ge=1)
    effectiveAt: str
    projectionLevel: str
    impressions: int | None = Field(ge=0)
    clicks: int | None = Field(ge=0)
    attributedOrders: int | None = Field(ge=0)
    spendCents: int | None = Field(ge=0)
    attributedSalesCents: int | None = Field(ge=0)
    rowEvidenceRef: str


class AdDefinition(StrictModel):
    version: str
    attributionWindowDays: int = Field(ge=1, le=90)
    attributionModel: str | None
    projectionLevel: str
    atomicityProof: str | None
    spendDeduplicationProof: str | None
    countsAreSubsets: bool | None
    minorUnitsPerMajor: Literal[100]


class AdPeriod(StrictModel):
    coverage: Literal["COMPLETE", "PARTIAL", "UNAVAILABLE"]
    mature: bool
    definition: AdDefinition
    rows: list[AdRow] = Field(max_length=20000)


class AdvertisingBundle(StrictModel):
    query: AdvertisingCaptureQuery
    current: AdPeriod
    baseline: AdPeriod | None
