"""Bounded, de-identified operations facts. Missing is never an empty successful query."""

import copy
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.clock import canonical
from commerce_hub.contracts.erp_normalization import NormalizationReport

RESOURCE_NAMES = (
    "purchaseOrders",
    "transportEvents",
    "documents",
    "receipts",
    "qualityInspections",
    "inventory",
    "transfers",
    "orders",
    "allocations",
    "packages",
    "outbounds",
    "trackingEvents",
    "tickets",
    "returns",
    "refunds",
    "voices",
    "cohorts",
    "shippingPlans",
    "shipments",
    "fbaDeliveries",
    "supplierDeliveries",
    "invoices",
)
SCENARIOS = {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}
ROW_FIELDS = set(
    "id storeId batchNo sourceId sourceSystem caseId purchaseId receiptId orderId packageId shipmentId returnId ticketId sku warehouseId fromWarehouseId toWarehouseId system asOf unit bucketSemantics orderedQty pendingQty receivedQty acceptedQty rejectedQty pendingInspectionQty inspectedQty defectiveQty stock reserved frozen unsellable available quantity allocatedQty dispatchedQty shippedQty returnedQty requestedQty authorizedQty approvedQty expectedQty deliveredQty maturedOrders qualityComplaints amount requestedAmount authorizedAmount approvedAmount actualAmount currency eta previousEta requiredDocuments documentType node occurredAt createdAt updatedAt promisedShipAt promisedDeliveryAt shippedAt deliveredAt receivedAt authorizedAt refundedAt status category issue final stage reversesId matureAt cohortId referenceId periodFrom periodTo definitionId planId approvalStatus destinationId sourceResource sourceRecordId".split()
)
NUMBER_FIELDS = set(
    "orderedQty pendingQty receivedQty acceptedQty rejectedQty pendingInspectionQty inspectedQty defectiveQty stock reserved frozen unsellable available quantity allocatedQty dispatchedQty shippedQty returnedQty requestedQty authorizedQty approvedQty expectedQty deliveredQty maturedOrders qualityComplaints amount requestedAmount authorizedAmount approvedAmount actualAmount".split()
)
TIME_FIELDS = set(
    "asOf eta previousEta occurredAt createdAt updatedAt promisedShipAt promisedDeliveryAt shippedAt deliveredAt receivedAt authorizedAt refundedAt matureAt periodFrom periodTo".split()
)


def as_time(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError()
        return dt
    except (ValueError, TypeError, AttributeError):
        raise HubError("OPERATIONS_TIMEZONE_REQUIRED", 400) from None


class Resource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["AVAILABLE", "UNAVAILABLE"]
    coverage: Literal["COMPLETE", "PARTIAL"] = "PARTIAL"
    reason: str | None = Field(default=None, max_length=500)
    records: list[dict] = Field(default_factory=list, max_length=20000)
    sourceSystem: str | None = None
    sourceVersion: str | None = None
    observedAt: str | None = None
    scopeLevel: Literal["STORE", "TENANT_SHARED"] = "STORE"


class Bundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schemaVersion: Literal["operations-v1"]
    tenantId: str = Field(min_length=1, max_length=64)
    environment: Literal["sandbox"]
    storeId: str = Field(min_length=1, max_length=64)
    sourceMode: Literal["fixture", "erp-readonly"]
    dataAsOf: str
    capturedAt: str
    datasetKind: Literal["SYNTHETIC_FIXTURE", "SYNTHETIC_TEACHING", "BUSINESS", "USER_MAINTAINED"] = "SYNTHETIC_FIXTURE"
    sourceLabel: str = Field(default="", max_length=256)
    mappingHash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    sharedStoreIds: list[str] = Field(default_factory=list, max_length=10)
    queryWindow: dict[str, str] | None = None
    resources: dict[str, Resource]
    normalization: NormalizationReport | None = None


def validate_bundle(value):
    if len(canonical(value).encode()) > 16 * 1024 * 1024:
        raise HubError("OPERATIONS_SIZE_LIMIT", 400)
    try:
        result = Bundle.model_validate(value).model_dump(mode="json")
    except (ValidationError, TypeError):
        raise HubError("OPERATIONS_BUNDLE_INVALID", 400) from None
    if as_time(result["dataAsOf"]) > as_time(result["capturedAt"]):
        raise HubError("OPERATIONS_CAPTURE_BEFORE_DATA", 400)
    window = result.get("queryWindow")
    if window is not None:
        try:
            if set(window) != {"fromDate", "toDate"}:
                raise ValueError()
            start, end = date.fromisoformat(window["fromDate"]), date.fromisoformat(window["toDate"])
            if start > end or (end - start).days > 31:
                raise ValueError()
        except (ValueError, TypeError):
            raise HubError("OPERATIONS_WINDOW_INVALID", 400) from None
    for name, group in result["resources"].items():
        if name not in RESOURCE_NAMES:
            raise HubError("OPERATIONS_RESOURCE_INVALID", 400)
        if group["status"] == "UNAVAILABLE" and (group["records"] or not group["reason"]):
            raise HubError("OPERATIONS_RESOURCE_INVALID", 400)
        if group.get("observedAt"):
            as_time(group["observedAt"])
        for row in group["records"]:
            if (
                not isinstance(row.get("id"), str)
                or not row["id"]
                or len(row["id"]) > 128
                or set(row) - ROW_FIELDS
            ):
                raise HubError("OPERATIONS_RECORD_INVALID", 400)
            for key in NUMBER_FIELDS & row.keys():
                if row[key] is None:
                    continue
                try:
                    n = Decimal(str(row[key]))
                    if not n.is_finite() or n < 0 or n > Decimal("1000000000000"):
                        raise InvalidOperation()
                    row[key] = format(n, "f")
                except (InvalidOperation, ValueError):
                    raise HubError("OPERATIONS_QUANTITY_INVALID", 400) from None
            for key in TIME_FIELDS & row.keys():
                if row[key] is not None:
                    as_time(row[key])
            if row.get("currency") and (len(row["currency"]) != 3 or not row["currency"].isupper()):
                raise HubError("OPERATIONS_CURRENCY_INVALID", 400)
            if "requiredDocuments" in row and (
                not isinstance(row["requiredDocuments"], list) or len(row["requiredDocuments"]) > 10
            ):
                raise HubError("OPERATIONS_DOCUMENTS_INVALID", 400)
    return result


def resource(bundle, name):
    group = bundle.get("resources", {}).get(name)
    if not group or group["status"] != "AVAILABLE":
        return None
    return copy.deepcopy(group["records"])
