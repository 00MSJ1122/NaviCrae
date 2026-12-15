"""Strict, independent internal-assistant contracts (no replenishment changes)."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

Route = Literal[
    "ORDER_STATUS", "INVENTORY", "DOCUMENT_QA", "PRODUCT_FAQ",
    "RETURN_GUIDANCE", "COMPLIANCE_CHECK", "PRODUCT_LIST", "UNKNOWN",
]


class AssistantModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True, alias_generator=to_camel)


class AskRequest(AssistantModel):
    question: str = Field(min_length=1, max_length=2000)
    conversation: bool = False
    previous_request_id: str | None = Field(default=None, pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
    store_id: str | None = Field(default=None, min_length=1, max_length=64)
    continuation_token: str | None = Field(default=None, min_length=20, max_length=256)
    clarification_answer: str | None = Field(default=None, min_length=1, max_length=2000)

    @field_validator("question", "clarification_answer")
    @classmethod
    def strip_nonempty(cls, value):
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("nonempty text required")
        return value


class AssistantSlots(AssistantModel):
    order_number: str | None = Field(default=None, max_length=128)
    sku: str | None = Field(default=None, max_length=128)
    warehouse: str | None = Field(default=None, max_length=128)
    store_id: str | None = Field(default=None, max_length=64)
    date_expression: str | None = Field(default=None, max_length=64)
    date_from: str | None = Field(default=None, max_length=10)
    date_to: str | None = Field(default=None, max_length=10)
    all_products: bool = False
    page: int = Field(default=1, ge=1, le=100000)
    page_size: int = Field(default=20, ge=1, le=50)
    sources: dict[str, str] = Field(default_factory=dict)


class Classification(AssistantModel):
    route: Route = "UNKNOWN"
    slots: AssistantSlots = Field(default_factory=AssistantSlots)
    score: float = Field(default=0.0, ge=0, le=1)
    reasons: list[str] = Field(default_factory=list)
    candidates: list[Route] = Field(default_factory=list)
    requires_model: bool = True
    source: Literal["RULE", "MODEL"] = "RULE"
    context_question: str | None = Field(default=None, max_length=2000)
    followup_questions: dict[str, str] = Field(default_factory=dict)


class AssistantResponse(AssistantModel):
    request_id: str
    context_question: str | None = Field(default=None, max_length=2000)
    status: Literal["NEEDS_INPUT", "PENDING", "ANSWERED", "NO_EVIDENCE", "CAPABILITY_NOT_CONNECTED", "FAILED"]
    route: Route = "UNKNOWN"
    slots: AssistantSlots = Field(default_factory=AssistantSlots)
    source: Literal["RULE", "MODEL"] = "RULE"
    classification_score: float = 0.0
    answer: str | None = None
    facts: dict = Field(default_factory=dict)
    evidence: list[dict] = Field(default_factory=list)
    as_of: str | None = None
    captured_at: str | None = None
    limitations: list[str] = Field(default_factory=list)
    usage: dict = Field(default_factory=dict)
    analysis_id: str | None = None
    clarification: dict | None = None
    verification: Literal["DETERMINISTIC", "MODEL_GROUNDED", "PENDING", "NONE"] = "NONE"
