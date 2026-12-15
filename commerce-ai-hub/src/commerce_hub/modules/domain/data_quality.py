"""Shared input completeness, freshness and SKU/store/warehouse identities."""

from datetime import timedelta
from commerce_hub.foundation.clock import parse_time, utcnow
from commerce_hub.modules.domain.replenishment_inputs import input_fields


def scope_key(sku, store, warehouse):
    from commerce_hub.foundation.clock import digest

    return digest([sku, store, warehouse])


def freshness(captured_at, max_age_minutes=1440, now=None):
    now = now or utcnow()
    try:
        captured = parse_time(captured_at)
        age = now - captured
        valid = -timedelta(minutes=5) <= age <= timedelta(minutes=max_age_minutes)
    except (ValueError, TypeError, AttributeError):
        valid = False
    return {
        "status": "FRESH" if valid else "STALE",
        "capturedAt": captured_at,
        "maxAgeMinutes": max_age_minutes,
        "reason": None if valid else "数据采集已过期或时间未知，请刷新后重新分析审批",
    }


def row_fact(row):
    metrics = row["metrics"]
    return {
        **{
            key: metrics[name]["value"]
            for key, name in {
                "stock": "stock",
                "available": "available",
                "dailyDemand": "dailyDemand",
                "leadDays": "leadDays",
                "safetyDays": "safetyDays",
                "moq": "moq",
                "pack": "pack",
            }.items()
        },
        "existingSupply": row.get("eligibleSupply"),
        "sku": row["sku"],
        "storeId": row["storeId"],
        "warehouseId": row["warehouseId"],
        "warehouse": row.get("warehouseName"),
        "supplierName": row.get("supplierName"),
        "unitCost": row.get("unitCost"),
        "currency": row.get("currency"),
        "inspected": row.get("inspected"),
        "defective": row.get("defective"),
        "manualInputAudit": row.get("manualInputAudit") or {},
        "configuredInputs": ["safetyDays"],
    }


def issues_for_fact(fact):
    return [
        {**field, "sku": fact["sku"], "storeId": fact.get("storeId"), "warehouseId": fact.get("warehouseId")}
        for field in input_fields(fact)
        if field["status"] != "READY"
    ]
