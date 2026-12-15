"""Strict shared transport and source vocabulary for the two read-only slices."""
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, model_validator
from commerce_hub.foundation.errors import HubError


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Window(StrictModel):
    from_: str = Field(alias="from")
    to: str


class CaptureQuery(StrictModel):
    storeId: str = Field(min_length=1, max_length=128)
    window: Window
    comparisonWindow: Window | None
    asOf: str
    currency: Literal["USD", "CNY"]
    businessTimezone: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def business_windows(self):
        try:
            zone = ZoneInfo(self.businessTimezone)
            cutoff = aware(self.asOf)
            if cutoff > datetime.now(timezone.utc):
                raise ValueError("future cutoff")
            windows = [self.window] + ([self.comparisonWindow] if self.comparisonWindow else [])
            parsed = []
            for w in windows:
                start, end = aware(w.from_), aware(w.to)
                local_start, local_end = start.astimezone(zone), end.astimezone(zone)
                days = (local_end.date() - local_start.date()).days
                if (local_start.time() != datetime.min.time() or local_end.time() != datetime.min.time()
                        or not 1 <= days <= 31 or start >= end or end > cutoff
                        or local_end.date() > datetime.now(zone).date()):
                    raise ValueError("incomplete business day")
                parsed.append((start, end, days))
            if len(parsed) == 2 and (parsed[1][1] != parsed[0][0] or parsed[1][2] != parsed[0][2]):
                raise ValueError("comparison must be adjacent and equal business days")
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise ValueError("INVALID_BUSINESS_WINDOW") from error
        return self


def aware(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timezone required")
    return result


class FinanceCaptureQuery(CaptureQuery):
    includeAdvertising: bool = False


class AdvertisingCaptureQuery(CaptureQuery):
    campaignId: str | None
    attributionWindowDays: int = Field(ge=1, le=90)


class CaptureRef(StrictModel):
    factRecordId: str = Field(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
    contentHash: str = Field(pattern=r"^[a-f0-9]{64}$")


class AnalysisCommand(StrictModel):
    captureRef: CaptureRef
    questionKind: str
    question: str = Field(max_length=1000)


PERFORMANCE_SCENARIOS = frozenset({"CONTRIBUTION", "ADS_OPERATIONS"})
QUESTION_MODES = {
    "CONTRIBUTION": {"FIN_REPORT": "DETERMINISTIC", "CONTRIBUTION_DIAGNOSIS": "DIAGNOSTIC"},
    "ADS_OPERATIONS": {"ADS_FUNNEL_REPORT": "DETERMINISTIC", "FUNNEL_CHANGE": "DIAGNOSTIC"},
}


def execution_mode(request):
    try:
        return QUESTION_MODES[request["scenario"]][request["parameters"]["questionKind"]]
    except KeyError:
        raise HubError("QUESTION_KIND_NOT_ENABLED", 400) from None


def validate_question(scenario, query, command):
    mode = execution_mode({"scenario": scenario, "parameters": {"questionKind": command.questionKind}})
    if mode == "DIAGNOSTIC" and (query.get("comparisonWindow") is None or not command.question.strip()):
        raise HubError("DIAGNOSTIC_COMPARISON_AND_QUESTION_REQUIRED", 400)
    return mode
