"""Bounded de-identified inventory explorer contracts."""

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from commerce_hub.contracts.operations import as_time
from commerce_hub.contracts.erp_normalization import NormalizationReport
from commerce_hub.foundation.clock import canonical
from commerce_hub.foundation.errors import HubError


class InventoryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    productIds: list[str] = Field(default_factory=list, max_length=200)
    productName: str = Field(default="", max_length=200)
    skus: list[str] = Field(default_factory=list, max_length=200)
    colors: list[str] = Field(default_factory=list, max_length=100)
    sizes: list[str] = Field(default_factory=list, max_length=100)
    warehouseIds: list[str] = Field(default_factory=list, max_length=100)
    storeIds: list[str] = Field(default_factory=list, max_length=10)
    dateFrom: str
    dateTo: str
    forecastDays: int = Field(default=30, ge=1, le=90)
    safetyDays: int = Field(default=7, ge=0, le=30)
    leadDaysOverride: int | None = Field(default=None, ge=0, le=365)
    groupBy: Literal["warehouse", "product"] = "product"
    riskOnly: bool = False
    page: int = Field(default=1, ge=1, le=100000)
    pageSize: int = Field(default=200, ge=1, le=500)

    @model_validator(mode="after")
    def window(self):
        first, last = date.fromisoformat(self.dateFrom), date.fromisoformat(self.dateTo)
        if first > last or (last - first).days >= 365:
            raise ValueError("business period must span1..365days")
        return self

    @model_validator(mode="after")
    def dimensions(self):
        for values in (self.productIds, self.skus, self.colors, self.sizes, self.warehouseIds, self.storeIds):
            if any(not isinstance(v, str) or not v.strip() or len(v) > 256 for v in values):
                raise ValueError("invalid dimension identifier")
        return self


class CompletionCenterQuery(InventoryQuery):
    """Use each store's current ERP window when no explicit legacy window is supplied."""
    dateFrom: str | None = None
    dateTo: str | None = None

    @model_validator(mode="after")
    def window(self):
        if self.dateFrom is None and self.dateTo is None:
            return self
        if self.dateFrom is None or self.dateTo is None:
            raise ValueError("both dates are required for an explicit period")
        return super().window()


class InventoryResource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["AVAILABLE", "UNAVAILABLE"]
    coverage: Literal["COMPLETE", "PARTIAL"] = "PARTIAL"
    reason: str | None = Field(default=None, max_length=1000)
    records: list[dict] = Field(default_factory=list, max_length=20000)
    observedAt: str | None = None


class InventoryBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schemaVersion: Literal["inventory-explorer-v1"]
    tenantId: str
    environment: Literal["sandbox"]
    storeIds: list[str] = Field(min_length=1, max_length=10)
    storeNames: dict[str, str] = Field(default_factory=dict)
    catalogScopeMode: Literal["TENANT", "STORE_SKUS"] = "TENANT"
    catalogScopeStoreIds: list[str] = Field(default_factory=list, max_length=10)
    sourceMode: Literal["fixture", "erp-readonly"]
    datasetKind: Literal["SYNTHETIC_FIXTURE", "SYNTHETIC_TEACHING", "BUSINESS", "USER_MAINTAINED"]
    mappingHash: str | None = None
    stockObservedAt: str
    capturedAt: str
    salesWindow: dict[str, str]
    resources: dict[str, InventoryResource]
    notices: list[str] = Field(default_factory=list, max_length=50)
    attributionIssues: list[dict] = Field(default_factory=list, max_length=20000)
    normalization: NormalizationReport | None = None


FIELDS = {
    "products": "id productId productName variantName sku color size category supplierName leadDays moq pack unitCost currency unit",
    "warehouses": "id name timeZone",
    "inventory": "id sku warehouseId storeId stock available reserved frozen unsellable inTransit asOf unit manualConfirmed revision ledgerVersion",
    "sales": "id sku warehouseId storeId soldQty openDemandQty fromDate toDate sourceRows sourceHash coverage reason",
    "arrivals": "id sku warehouseId storeId quantity eta status sourceType",
    "batches": "id sku warehouseId storeId remainingQty receivedAt ageDays asOf revision ledgerVersion sourceReason",
    "losses": "id sku warehouseId storeId quantity occurredAt status",
    "history": "id sku warehouseId storeId asOf stock available unit reason",
    "inbounds": "id sku warehouseId storeId quantity occurredAt status",
    "quality": "id sku warehouseId storeId inspectedQty defectiveQty blocked",
}
NUMBERS = set(
    "stock available reserved frozen unsellable inTransit soldQty openDemandQty sourceRows quantity remainingQty ageDays leadDays moq pack unitCost inspectedQty defectiveQty".split()
)
TIMES = {"asOf", "eta", "receivedAt", "occurredAt"}


def validate_inventory_bundle(value):
    if len(canonical(value).encode()) > 16 * 1024 * 1024:
        raise HubError("INVENTORY_SIZE_LIMIT", 400)
    try:
        result = InventoryBundle.model_validate(value).model_dump(mode="json")
        InventoryQuery(dateFrom=result["salesWindow"]["fromDate"], dateTo=result["salesWindow"]["toDate"])
    except (ValueError, TypeError, KeyError):
        raise HubError("INVENTORY_BUNDLE_INVALID", 400) from None
    if as_time(result["stockObservedAt"]) > as_time(result["capturedAt"]):
        raise HubError("INVENTORY_TIME_INVALID", 400)
    allowed_issue_fields = {"id", "sourceType", "sourceId", "sku", "storeId", "warehouseId", "warehouseName", "reason", "status", "sourceHash"}
    for issue in result["attributionIssues"]:
        if (set(issue) - allowed_issue_fields or issue.get("storeId") not in result["storeIds"] + ["TENANT_SHARED"]
            or issue.get("status") != "PENDING" or not issue.get("id") or not issue.get("reason")
            or any(v is not None and (not isinstance(v, str) or len(v) > 4096) for v in issue.values())):
            raise HubError("INVENTORY_ATTRIBUTION_INVALID", 400)
    for name, group in result["resources"].items():
        if (
            name not in FIELDS
            or group["status"] == "UNAVAILABLE"
            and (group["records"] or not group["reason"])
        ):
            raise HubError("INVENTORY_RESOURCE_INVALID", 400)
        if group["observedAt"]:
            as_time(group["observedAt"])
        for row in group["records"]:
            if (
                not isinstance(row.get("id"), str)
                or not row["id"]
                or len(row["id"]) > 256
                or set(row) - set(FIELDS[name].split())
                or row.get("storeId") is not None
                and row["storeId"] not in result["storeIds"]
            ):
                raise HubError("INVENTORY_RECORD_INVALID", 400)
            for key, item in row.items():
                if item is None:
                    continue
                if isinstance(item, (dict, list, tuple, set)) or not isinstance(
                    item, (str, int, float, bool)
                ):
                    raise HubError("INVENTORY_RECORD_INVALID", 400)
                if isinstance(item, str) and len(item) > 4096:
                    raise HubError("INVENTORY_RECORD_INVALID", 400)
                if key in {"blocked", "manualConfirmed"} and not isinstance(item, bool):
                    raise HubError("INVENTORY_RECORD_INVALID", 400)
            for key in NUMBERS & row.keys():
                if row[key] is None:
                    continue
                try:
                    number = Decimal(str(row[key]))
                    if not number.is_finite() or number < 0 or number > Decimal("1e12"):
                        raise InvalidOperation()
                    row[key] = format(number, "f")
                except (InvalidOperation, ValueError):
                    raise HubError("INVENTORY_NUMBER_INVALID", 400) from None
            for key in TIMES & row.keys():
                if row[key] is not None:
                    if name == 'history' and key == 'asOf' and isinstance(row[key], str) and len(row[key]) == 10:
                        try:
                            date.fromisoformat(row[key])
                        except ValueError:
                            raise HubError('INVENTORY_TIME_INVALID', 400) from None
                    else:
                        as_time(row[key])
    return result
