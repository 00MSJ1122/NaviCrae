"""Bounded, de-identified evidence about ERP format conversion."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class NormalizationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource: str = Field(max_length=100)
    sourceId: str | None = Field(default=None, max_length=256)
    field: str = Field(max_length=200)
    state: Literal["MISSING", "INVALID"]
    sourceValue: str | int | float | bool | None = None


class NormalizationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["erp-normalization-v1"] = "erp-normalization-v1"
    converted: int = Field(default=0, ge=0)
    missing: int = Field(default=0, ge=0)
    invalid: int = Field(default=0, ge=0)
    issues: list[NormalizationIssue] = Field(default_factory=list, max_length=200)
    truncated: bool = False
