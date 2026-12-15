"""SPU review acquisition and evidence-grounded model outputs."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal[
    "SIZE_FIT", "MATERIAL", "WORKMANSHIP", "COLOR_APPEARANCE", "FUNCTION",
    "PACKAGING", "DELIVERY", "SERVICE", "VALUE", "OTHER",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CaptureBody(StrictModel):
    storeIds: list[str] | None = Field(default=None, min_length=1, max_length=100)
    storeId: str | None = Field(default=None, min_length=1, max_length=64)
    dateFrom: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    dateTo: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @model_validator(mode="after")
    def valid_stores(self):
        if self.storeId is not None and self.storeIds is not None:
            raise ValueError("Choose storeIds or storeId")
        if self.storeIds is not None and (len(set(self.storeIds)) != len(self.storeIds)
                or any(not s or len(s) > 64 for s in self.storeIds)):
            raise ValueError("Store identities must be unique and nonempty")
        return self


class AnalysisBody(StrictModel):
    captureId: str = Field(min_length=26, max_length=26)
    productKey: str = Field(min_length=1, max_length=200)


class Mention(StrictModel):
    category: Category
    sentiment: Literal["NEGATIVE", "POSITIVE", "NEUTRAL"]
    quote: str = Field(min_length=2, max_length=240)


class SuggestedMention(StrictModel):
    category: Category
    quote: str = Field(min_length=2, max_length=240)


class ClassifiedReview(StrictModel):
    id: str = Field(min_length=1, max_length=32)
    mentions: list[Mention] = Field(max_length=12)
    suggestions: list[SuggestedMention] = Field(default_factory=list, max_length=4)


class BatchResult(StrictModel):
    reviews: list[ClassifiedReview] = Field(min_length=1, max_length=8)


class Finding(StrictModel):
    category: Category
    finding: str = Field(min_length=2, max_length=500)
    evidenceIds: list[str] = Field(min_length=1, max_length=4)


class CustomerSuggestion(StrictModel):
    category: Category
    suggestion: str = Field(min_length=2, max_length=500)
    evidenceIds: list[str] = Field(min_length=1, max_length=4)


class Improvement(StrictModel):
    category: Category
    priority: Literal["P1", "P2", "P3"]
    action: str = Field(min_length=2, max_length=600)
    owner: str = Field(min_length=2, max_length=80)
    validation: str = Field(min_length=2, max_length=500)
    evidenceIds: list[str] = Field(min_length=1, max_length=4)


class SpuSynthesis(StrictModel):
    summary: str = Field(min_length=2, max_length=1600)
    findings: list[Finding] = Field(max_length=10)
    customerSuggestions: list[CustomerSuggestion] = Field(max_length=10)
    improvements: list[Improvement] = Field(max_length=12)
