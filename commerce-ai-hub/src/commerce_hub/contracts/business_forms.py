"""Platform form requests. Approval and ERP execution are separate commands."""

from pydantic import BaseModel, ConfigDict, Field


class ExtractFormBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    businessType: str = Field(min_length=1, max_length=40)
    storeId: str = Field(min_length=1, max_length=64)
    sourceResource: str | None = Field(default=None, max_length=40)
    sourceId: int | None = Field(default=None, gt=0, strict=True)
    text: str = Field(default="", max_length=50000)
    filename: str | None = Field(default=None, max_length=200)
    contentBase64: str | None = Field(default=None, max_length=700000)


class EditFormBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)
    values: dict = Field(max_length=40)
    reason: str = Field(min_length=2, max_length=500)


class FormDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: int = Field(ge=1, strict=True)
    note: str = Field(default="", max_length=500)

