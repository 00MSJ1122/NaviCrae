"""Deterministic, read-only supply operations analysis (stages 08–10)."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json


_STAGES = {
    "08": ("purchaseOrders", "transportEvents", "documents", "orders"),
    "09": ("purchaseOrders", "receipts", "qualityInspections"),
    "10": ("inventory", "transfers"),
}
_FIELDS = {
    "purchaseOrders": "id sku warehouseId orderedQty pendingQty receivedQty eta previousEta requiredDocuments status",
    "transportEvents": "id purchaseId sku occurredAt node eta",
    "documents": "id purchaseId documentType status",
    "receipts": "id purchaseId sku warehouseId receivedQty acceptedQty rejectedQty pendingInspectionQty occurredAt",
    "qualityInspections": "id receiptId sku inspectedQty defectiveQty status",
    "inventory": "id sku warehouseId system asOf stock reserved frozen unsellable available bucketSemantics unit",
    "transfers": "id sku fromWarehouseId toWarehouseId quantity dispatchedQty receivedQty status",
    "orders": "id sku quantity allocatedQty status promisedShipAt promisedDeliveryAt",
}


def analyze_supply(bundle: dict, asof: str) -> dict:
    """Analyze a validated resource bundle without changing it or performing I/O.

    Totals with unavailable/conflicting contributors are unknown (None), never zero.
    Purchase receivedQty/pendingQty are reconciliation hints, not additive supply.
    """
    cutoff = datetime.fromisoformat(asof.replace("Z", "+00:00"))
    if cutoff.tzinfo is None:
        raise ValueError("asof must include timezone")
    result: dict = {"findings": [], "metrics": [], "gaps": [], "suggestions": [], "stages": []}
    resources = bundle.get("resources", {})
    rows: dict[str, list[dict]] = {}
    available: dict[str, bool] = {}
    corrupt: set[str] = set()
    future_inventory_scopes = set()

    def inventory_scope(row):
        # Different batches/stores are additive stock, not disagreeing snapshots.
        return (row.get("sku"), row.get("warehouseId"), row.get("unit"),
                row.get("storeId"), row.get("batchNo"))

    def gap(stage, resource, reason):
        result["gaps"].append(dict(stage=stage, resource=resource, reason=reason))

    def resource_gap(resource, reason):
        for stage, names in _STAGES.items():
            if resource in names:
                gap(stage, resource, reason)

    def ref(resource, row):
        return f"{resource}/{row.get('id', '<missing>')}"

    def finding(code, stage, resource, row, message, refs=None, severity="MEDIUM"):
        result["findings"].append(
            dict(
                code=code,
                stage=stage,
                severity=severity,
                subjectType=resource,
                subjectId=str(row.get("id", "<missing>")),
                sku=row.get("sku"),
                warehouseId=row.get("warehouseId"),
                message=message,
                evidenceRefs=sorted(set(refs or [ref(resource, row)])),
            )
        )

    def number(resource, row, field):
        value = row.get(field)
        if value is None:
            resource_gap(resource, f"{ref(resource, row)} missing {field}")
            return None
        try:
            parsed = Decimal(str(value))
            if not parsed.is_finite() or parsed < 0:
                raise InvalidOperation
            return parsed
        except (InvalidOperation, ValueError):
            resource_gap(resource, f"{ref(resource, row)} invalid nonnegative quantity {field}")
            return None

    def date(resource, row, field):
        value = row.get(field)
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError
            return parsed
        except (ValueError, TypeError):
            resource_gap(resource, f"{ref(resource, row)} missing or invalid timezone date {field}")
            return None

    def metric(code, value, unit="quantity"):
        text = None if value is None else format(value, "f")
        if text and "." in text:
            text = text.rstrip("0").rstrip(".")
        result["metrics"].append(dict(code=code, value=text, unit=unit))

    def total(resource, field):
        if not available[resource] or resource in corrupt:
            return None
        quantities = [number(resource, row, field) for row in rows[resource]]
        return None if None in quantities else sum(quantities, Decimal(0))

    for resource in _FIELDS:
        source = resources.get(resource, {})
        available[resource] = source.get("status") == "AVAILABLE"
        rows[resource] = []
        if not available[resource]:
            resource_gap(resource, source.get("reason") or "resource unavailable or not provided")
            continue
        if source.get("coverage") == "PARTIAL":
            resource_gap(resource, "Resource coverage is PARTIAL; totals and completeness are unknown")
            corrupt.add(resource)
        grouped = defaultdict(list)
        for row in source.get("records", []):
            missing = [field for field in _FIELDS[resource].split() if row.get(field) is None]
            for field in missing:
                resource_gap(resource, f"{ref(resource, row)} missing {field}")
            if resource == "inventory" and any(
                not row.get(field) for field in ("sku", "warehouseId", "unit", "asOf", "system")
            ):
                corrupt.add(resource)
            if "id" in missing:
                corrupt.add(resource)
                continue
            grouped[str(row["id"])].append(row)
        for identity in sorted(grouped):
            group = grouped[identity]
            variants = {json.dumps(row, sort_keys=True, ensure_ascii=False) for row in group}
            if len(variants) > 1:
                row = {"id": identity}
                finding(
                    "DUPLICATE_ID_CONFLICT",
                    "09"
                    if resource == "receipts"
                    else next(s for s, names in _STAGES.items() if resource in names),
                    resource,
                    row,
                    "Conflicting records share an ID; all variants excluded.",
                    severity="HIGH",
                )
                resource_gap(resource, f"{resource}/{identity} conflicting duplicate ID")
                corrupt.add(resource)
                continue
            row = group[0]
            event_time_field = (
                "occurredAt"
                if resource in ("transportEvents", "receipts")
                else ("asOf" if resource == "inventory" else None)
            )
            if event_time_field:
                occurred = date(resource, row, event_time_field)
                if occurred is None:
                    corrupt.add(resource)
                    continue
                if occurred > cutoff:
                    stage = (
                        "08" if resource == "transportEvents" else "09" if resource == "receipts" else "10"
                    )
                    finding(
                        "FUTURE_EVENT", stage, resource, row, "Future record excluded from as-of analysis."
                    )
                    resource_gap(resource, f"{ref(resource, row)} future record excluded")
                    if resource == "inventory":
                        future_inventory_scopes.add(inventory_scope(row))
                    continue
            rows[resource].append(row)

    purchases = rows["purchaseOrders"]
    for purchase in purchases:
        pid, sku = purchase.get("id"), purchase.get("sku")
        events = [
            row for row in rows["transportEvents"] if row.get("purchaseId") == pid and row.get("sku") == sku
        ]
        events.sort(key=lambda row: (date("transportEvents", row, "occurredAt"), str(row["id"])))
        # The latest node with a usable ETA wins; the PO ETA is the fallback.
        valid_events = [(event, date("transportEvents", event, "eta")) for event in events]
        valid_events = [(event, eta) for event, eta in valid_events if eta is not None]
        latest = valid_events[-1] if valid_events else None
        eta = latest[1] if latest else date("purchaseOrders", purchase, "eta")
        previous = date("purchaseOrders", purchase, "previousEta")
        eta_refs = [ref("purchaseOrders", purchase)]
        if latest:
            eta_refs.append(ref("transportEvents", latest[0]))
        if eta and previous and eta > previous:
            finding(
                "ETA_DELAY",
                "08",
                "purchaseOrders",
                purchase,
                f"Latest ETA {eta.isoformat()} is later than previous ETA {previous.isoformat()}.",
                eta_refs,
            )
        if available["documents"] and "documents" not in corrupt:
            for required in sorted(set(purchase.get("requiredDocuments") or [])):
                docs = [
                    row
                    for row in rows["documents"]
                    if row.get("purchaseId") == pid and row.get("documentType") == required
                ]
                if not docs or not any(row.get("status") == "VERIFIED" for row in docs):
                    finding(
                        "DOCUMENT_UNVERIFIED" if docs else "DOCUMENT_MISSING",
                        "08",
                        "purchaseOrders",
                        purchase,
                        f"Required document {required} has no VERIFIED record.",
                        [ref("purchaseOrders", purchase)] + [ref("documents", row) for row in docs],
                    )
        if eta:
            for order in rows["orders"]:
                if order.get("sku") != sku or order.get("status") in (
                    "CANCELLED",
                    "CANCELED",
                    "CLOSED",
                    "FULFILLED",
                    "SHIPPED",
                    "DELIVERED",
                ):
                    continue
                if order.get("status") not in {"OPEN", "PENDING", "PROCESSING"}:
                    resource_gap("orders", f"{ref('orders', order)} unknown active order state")
                    continue
                quantity = number("orders", order, "quantity")
                number("orders", order, "allocatedQty")
                promises = [
                    date("orders", order, field) for field in ("promisedShipAt", "promisedDeliveryAt")
                ]
                if (
                    quantity is not None
                    and quantity > 0
                    and any(promise is not None and promise < eta for promise in promises)
                ):
                    finding(
                        "ORDER_ETA_RISK",
                        "08",
                        "orders",
                        order,
                        "Unfulfilled SKU demand is promised before supply ETA; fulfillment risk requires review.",
                        eta_refs + [ref("orders", order)],
                    )

    receipts = rows["receipts"]
    purchase_index = {row["id"]: row for row in purchases}
    reference_conflict = False
    for row in receipts:
        receipt_purchase = purchase_index.get(row.get("purchaseId"))
        if receipt_purchase and (
            row.get("sku") != receipt_purchase.get("sku")
            or row.get("warehouseId") != receipt_purchase.get("warehouseId")
        ):
            reference_conflict = True
            finding(
                "RECEIPT_REFERENCE_CONFLICT",
                "09",
                "receipts",
                row,
                "Receipt SKU or warehouse differs from its purchase.",
                [ref("receipts", row), ref("purchaseOrders", receipt_purchase)],
                "HIGH",
            )
            resource_gap("receipts", f"{ref('receipts', row)} purchase scope conflict")
        elif receipt_purchase is None:
            reference_conflict = True
            resource_gap("receipts", f"{ref('receipts', row)} purchase reference unavailable")
        quantities = [
            number("receipts", row, field)
            for field in ("receivedQty", "acceptedQty", "rejectedQty", "pendingInspectionQty")
        ]
        if None not in quantities and quantities[0] != sum(quantities[1:]):
            finding(
                "RECEIPT_QUANTITY_CONFLICT",
                "09",
                "receipts",
                row,
                "Actual receipt differs from accepted + rejected + pending inspection quantities.",
                severity="HIGH",
            )
    receipt_index = {row["id"]: row for row in receipts}
    quality_by_receipt = defaultdict(list)
    for quality in rows["qualityInspections"]:
        quality_by_receipt[quality.get("receiptId")].append(quality)
        inspected = number("qualityInspections", quality, "inspectedQty")
        defective = number("qualityInspections", quality, "defectiveQty")
        receipt_row = receipt_index.get(quality.get("receiptId"))
        actual = number("receipts", receipt_row, "receivedQty") if receipt_row else None
        if not receipt_row:
            resource_gap(
                "qualityInspections", f"{ref('qualityInspections', quality)} receipt reference unavailable"
            )
        if (
            (inspected is not None and defective is not None and defective > inspected)
            or (inspected is not None and actual is not None and inspected > actual)
            or (receipt_row and quality.get("sku") != receipt_row.get("sku"))
        ):
            finding(
                "QUALITY_QUANTITY_CONFLICT",
                "09",
                "qualityInspections",
                quality,
                "Inspection quantities or SKU contradict the receipt.",
                [ref("qualityInspections", quality)]
                + ([ref("receipts", receipt_row)] if receipt_row else []),
                "HIGH",
            )

    for receipt_id, inspections in quality_by_receipt.items():
        receipt_row = receipt_index.get(receipt_id)
        if not receipt_row:
            continue
        actual = number("receipts", receipt_row, "receivedQty")
        inspected = [number("qualityInspections", row, "inspectedQty") for row in inspections]
        if actual is not None and None not in inspected and sum(inspected, Decimal(0)) > actual:
            finding(
                "QUALITY_QUANTITY_CONFLICT",
                "09",
                "receipts",
                receipt_row,
                "Combined inspected quantity exceeds the actual receipt.",
                [ref("receipts", receipt_row)] + [ref("qualityInspections", row) for row in inspections],
                "HIGH",
            )
        accepted = number("receipts", receipt_row, "acceptedQty")
        defective = [number("qualityInspections", row, "defectiveQty") for row in inspections]
        if (
            actual is not None
            and accepted is not None
            and None not in defective
            and accepted + sum(defective, Decimal(0)) > actual
        ):
            finding(
                "QUALITY_QUANTITY_CONFLICT",
                "09",
                "receipts",
                receipt_row,
                "Accepted quantity and linked defective quantity exceed the actual receipt.",
                [ref("receipts", receipt_row)] + [ref("qualityInspections", row) for row in inspections],
                "HIGH",
            )

    net = (
        Decimal(0)
        if available["purchaseOrders"]
        and available["receipts"]
        and not ({"purchaseOrders", "receipts"} & corrupt)
        and not reference_conflict
        else None
    )
    for purchase in purchases:
        matching = [
            r
            for r in receipts
            if r.get("purchaseId") == purchase.get("id")
            and r.get("sku") == purchase.get("sku")
            and r.get("warehouseId") == purchase.get("warehouseId")
        ]
        actuals = [number("receipts", row, "receivedQty") for row in matching]
        ordered = number("purchaseOrders", purchase, "orderedQty")
        # Validate but never add pendingQty/receivedQty to actual receipt supply.
        number("purchaseOrders", purchase, "pendingQty")
        number("purchaseOrders", purchase, "receivedQty")
        if (
            ordered is None
            or None in actuals
            or not available["receipts"]
            or "receipts" in corrupt
            or not purchase.get("sku")
            or not purchase.get("warehouseId")
        ):
            net = None
            continue
        actual = sum(actuals, Decimal(0))
        cancelled = purchase.get("status") in {"CANCELLED", "CANCELED"}
        completed = not cancelled and (
            purchase.get("status") in {"CLOSED", "RECEIVED_COMPLETE", "FINAL"}
            or any(r.get("final") is True for r in matching)
        )
        closed = cancelled or completed
        if net is not None and not closed:
            net += max(ordered - actual, Decimal(0))
        refs = [ref("purchaseOrders", purchase)] + [ref("receipts", r) for r in matching]
        if actual > ordered:
            finding(
                "OVER_RECEIPT",
                "09",
                "purchaseOrders",
                purchase,
                "Actual receipts exceed ordered quantity.",
                refs,
                "HIGH",
            )
        elif actual < ordered and completed:
            finding(
                "SHORT_RECEIPT",
                "09",
                "purchaseOrders",
                purchase,
                "Completed receipt quantity is below ordered quantity.",
                refs,
            )
    metric("net_unreceived_supply", net)
    for code, field in (
        ("received_quantity", "receivedQty"),
        ("accepted_quantity", "acceptedQty"),
        ("pending_inspection_quantity", "pendingInspectionQty"),
        ("rejected_quantity", "rejectedQty"),
    ):
        metric(code, total("receipts", field))

    scopes = defaultdict(list)
    inventory_numbers = {}
    for row in rows["inventory"]:
        quantities = [
            number("inventory", row, field)
            for field in ("stock", "reserved", "frozen", "unsellable", "available")
        ]
        inventory_numbers[row["id"]] = quantities
        if row.get("bucketSemantics") != "DISJOINT":
            resource_gap(
                "inventory", f"{ref('inventory', row)} bucket semantics do not establish disjoint quantities"
            )
        elif row.get("unit") and None not in quantities and quantities[0] != sum(quantities[1:]):
            finding(
                "INVENTORY_BUCKET_CONFLICT",
                "10",
                "inventory",
                row,
                "Disjoint stock buckets do not sum to stock.",
                severity="HIGH",
            )
        if row.get("unit") and row.get("sku") and row.get("warehouseId") and row.get("system"):
            scopes[(*inventory_scope(row), date("inventory", row, "asOf"))].append(row)
    disagreement = False
    for scope in sorted(scopes, key=str):
        group = scopes[scope]
        for i, left in enumerate(group):
            for right in group[i + 1 :]:
                if any(
                    a is not None and b is not None and a != b
                    for a, b in zip(inventory_numbers[left["id"]], inventory_numbers[right["id"]])
                ):
                    disagreement = True
                    same_system = left["system"] == right["system"]
                    finding(
                        "INVENTORY_SNAPSHOT_CONFLICT" if same_system else "INVENTORY_SYSTEM_DIFFERENCE",
                        "10",
                        "inventory",
                        left,
                        "Same SKU, warehouse, timestamp and unit have conflicting quantities.",
                        [ref("inventory", left), ref("inventory", right)],
                        "HIGH",
                    )
                    if same_system:
                        resource_gap(
                            "inventory",
                            f"{ref('inventory', left)} and {ref('inventory', right)} conflict within one system snapshot",
                        )
    latest_inventory: dict[tuple, dict] = {}
    for row in rows["inventory"]:
        key = inventory_scope(row)
        previous = latest_inventory.get(key)
        stamp = date("inventory", row, "asOf")
        if previous is None or stamp > date("inventory", previous, "asOf"):
            latest_inventory[key] = row
    units = {row.get("unit") for row in latest_inventory.values()}
    if future_inventory_scopes - set(latest_inventory):
        corrupt.add("inventory")
        resource_gap("inventory", "Some inventory scopes have only future snapshots; as-of total is unknown")
    inv_total = (
        Decimal(0) if available["inventory"] and "inventory" not in corrupt and not disagreement else None
    )
    if len(units) > 1 or None in units:
        resource_gap("inventory", "Inventory units are missing or incompatible for a total")
        inv_total = None
    for row in latest_inventory.values():
        value = number("inventory", row, "available")
        if value is None:
            inv_total = None
        elif inv_total is not None:
            inv_total += value
    metric(
        "inventory_available",
        inv_total,
        next(iter(units)) if len(units) == 1 and None not in units else "quantity",
    )
    transit = Decimal(0) if available["transfers"] and "transfers" not in corrupt else None
    for row in rows["transfers"]:
        quantity = number("transfers", row, "quantity")
        dispatched = number("transfers", row, "dispatchedQty")
        received = number("transfers", row, "receivedQty")
        if None in (quantity, dispatched, received):
            transit = None
        elif received > dispatched or dispatched > quantity:
            finding(
                "TRANSFER_QUANTITY_CONFLICT",
                "10",
                "transfers",
                row,
                "Transfer must satisfy received <= dispatched <= quantity.",
                severity="HIGH",
            )
            transit = None
        elif transit is not None:
            transit += dispatched - received
    metric("transfer_in_transit", transit)

    from .erp_business import analyze_erp_supply

    extra = analyze_erp_supply(bundle, asof)
    for result_key in ("findings", "metrics", "gaps"):
        result[result_key].extend(extra[result_key])

    # Advisory review only: no procurement, ERP mutation, allocation, or transfer instructions.
    for item in result["findings"]:
        result["suggestions"].append(
            dict(
                code=f"REVIEW_{item['code']}",
                stage=item["stage"],
                subjectId=item["subjectId"],
                message="Review the cited source evidence and reconcile the reported risk.",
            )
        )
    for stage, names in _STAGES.items():
        status = "COMPLETE"
        if not any(available[name] for name in names):
            status = "UNAVAILABLE"
        elif any(item["stage"] == stage for item in result["gaps"]):
            status = "PARTIAL"
        result["stages"].append(dict(code=stage, status=status))
    for key in result:
        unique = {json.dumps(item, sort_keys=True, ensure_ascii=False): item for item in result[key]}
        result[key] = [unique[key] for key in sorted(unique)]
    return result
