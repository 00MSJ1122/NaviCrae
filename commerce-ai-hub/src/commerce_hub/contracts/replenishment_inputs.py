from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ManualInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    stock: Decimal | None = Field(default=None, ge=0, le=1e12)
    available: Decimal | None = Field(default=None, ge=0, le=1e12)
    pack: Decimal | None = Field(default=None, gt=0, le=1e12)
    dailyDemand: Decimal | None = Field(default=None, ge=0, le=1e12)
    safetyDays: int | None = Field(default=None, ge=0, le=3650)
    existingSupply: Decimal | None = Field(default=None, ge=0, le=1e12)
    leadDays: int | None = Field(default=None, ge=0, le=3650)
    moq: Decimal | None = Field(default=None, ge=0, le=1e12)
    unitCost: Decimal | None = Field(default=None, ge=0, le=1e12)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    supplierName: str | None = Field(default=None, min_length=1, max_length=256)
    warehouse: str | None = Field(default=None, min_length=1, max_length=256)
    inspected: int | None = Field(default=None, ge=0, le=10**12)
    defective: int | None = Field(default=None, ge=0, le=10**12)


class ManualInputBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    values: ManualInputs
    reason: str = Field(min_length=1, max_length=500)
