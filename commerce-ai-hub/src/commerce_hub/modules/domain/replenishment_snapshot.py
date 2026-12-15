from typing import Any
from decimal import Decimal
from commerce_hub.modules.domain.replenishment_ports import SkuSnapshot


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _parse_dt(value: Any):
    if not value:
        return None
    from datetime import datetime

    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _days(value: Any) -> int | None:
    parsed = _dec(value)
    if parsed is None or not parsed.is_finite() or parsed < 0 or parsed != parsed.to_integral_value():
        return None
    return int(parsed)


def _to_snapshot(item: dict[str, Any]) -> SkuSnapshot:
    return SkuSnapshot(
        sku=item["sku"],
        warehouse=item.get("warehouse"),
        available=_dec(item.get("available")),
        existing_supply=_dec(item.get("existingSupply")),
        daily_demand=_dec(item.get("dailyDemand")),
        lead_days=_days(item.get("leadDays")),
        safety_days=_days(item.get("safetyDays")),
        moq=_dec(item.get("moq")),
        pack=_dec(item.get("pack")),
        unit_cost=_dec(item.get("unitCost")),
        supplier_name=item.get("supplierName"),
        arrival_day=item.get("arrivalDay"),
        first_shortage_day=item.get("firstShortageDay"),
        quality=item.get("quality", {}),
        buckets=item.get("buckets"),
        extra={k: v for k, v in item.items() if k not in _KNOWN},
    )


_KNOWN = {
    "sku",
    "warehouse",
    "available",
    "existingSupply",
    "dailyDemand",
    "leadDays",
    "safetyDays",
    "moq",
    "pack",
    "unitCost",
    "supplierName",
    "arrivalDay",
    "firstShortageDay",
    "quality",
    "buckets",
}
