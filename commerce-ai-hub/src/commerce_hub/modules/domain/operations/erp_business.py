"""Quantity checks for ERP supply documents, independent of customer parcel evidence."""

from decimal import Decimal, InvalidOperation
from datetime import datetime


def analyze_erp_supply(bundle, asof):
    result = {k: [] for k in ("findings", "metrics", "gaps", "suggestions")}
    cutoff = datetime.fromisoformat(asof.replace("Z", "+00:00"))
    for name, stage in (
        ("shippingPlans", "08"),
        ("fbaDeliveries", "08"),
        ("shipments", "08"),
        ("supplierDeliveries", "09"),
    ):
        group = bundle.get("resources", {}).get(name)
        if group is None:
            continue

        def gap(reason):
            result["gaps"].append({"stage": stage, "resource": name, "reason": reason})

        if group.get("status") != "AVAILABLE" or group.get("coverage") != "COMPLETE":
            gap(group.get("reason") or "INCOMPLETE_ERP_SOURCE")
        for row in group.get("records", []):
            ref = name + "/" + row["id"]
            updated = row.get("updatedAt")
            if not updated:
                gap(ref + " missing updatedAt; as-of state unknown")
                continue
            if datetime.fromisoformat(updated.replace("Z", "+00:00")) > cutoff:
                gap(ref + " source state updated after as-of; excluded")
                continue

            def number(field):
                try:
                    n = Decimal(str(row.get(field)))
                    return n if n.is_finite() and n >= 0 else None
                except (InvalidOperation, ValueError):
                    return None

            checks = []
            if name in {"fbaDeliveries", "supplierDeliveries"}:
                expected, shipped, received = number("quantity"), number("shippedQty"), number("receivedQty")
                if received is None or (name == "fbaDeliveries" and shipped is None):
                    gap(ref + " missing per-SKU actual quantities; no header allocation inferred")
                if (
                    received is not None
                    and shipped is not None
                    and name == "fbaDeliveries"
                    and received > shipped
                ):
                    checks.append(
                        (
                            "FBA_RECEIPT_EXCEEDS_SHIPMENT",
                            "FBA接收数量大于实际发货数量，需核对发货与接收凭证。",
                        )
                    )
                if expected is not None and received is not None and received > expected:
                    checks.append(
                        ("SUPPLY_RECEIPT_EXCEEDS_PLANNED", "接收数量大于该SKU单据计划数量，需复核。")
                    )
                if expected is not None and shipped is not None and shipped > expected:
                    checks.append(
                        ("FBA_SHIPMENT_EXCEEDS_PLANNED", "FBA实际发货数量大于该SKU计划数量，需复核。")
                    )
            for code, message in checks:
                result["findings"].append(
                    {
                        "code": code,
                        "stage": stage,
                        "severity": "HIGH",
                        "subjectType": name,
                        "subjectId": row["id"],
                        "sku": row.get("sku"),
                        "warehouseId": row.get("warehouseId"),
                        "message": message,
                        "evidenceRefs": [ref],
                    }
                )
                result["suggestions"].append(
                    {
                        "code": "REVIEW_" + code,
                        "stage": stage,
                        "subjectId": row["id"],
                        "message": "在原系统核对对应SKU单据和实收凭证。",
                    }
                )
    return result
