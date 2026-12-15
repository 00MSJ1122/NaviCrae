"""Required replenishment facts: unknown values stay unknown until a person confirms them."""

from decimal import Decimal, InvalidOperation

INPUT_POLICY_VERSION = "manual-required-v2"
INPUT_FIELDS = {
    "stock": ("库存总量", "件"),
    "available": ("可售库存", "件"),
    "pack": ("箱规", "件/箱"),
    "dailyDemand": ("日均销量", "件/天"),
    "safetyDays": ("安全天数", "天"),
    "existingSupply": ("本次可抵扣的有效在途", "件"),
    "leadDays": ("采购交期", "天"),
    "moq": ("最低起订量", "件"),
    "unitCost": ("采购单价", "元/件"),
    "currency": ("采购币种", "币种代码"),
    "supplierName": ("供应商", "名称"),
    "warehouse": ("采购入库仓库", "名称"),
    "inspected": ("质检受检数量", "件"),
    "defective": ("质检次品数量", "件"),
}
TEXT_FIELDS = {"supplierName", "warehouse", "currency"}
OPTIONAL_FIELDS = {"stock", "inspected", "defective", "supplierName", "warehouse", "currency"}
FIELD_IMPACTS = {
    "stock": "库存核对", "available": "净缺口、补货数量", "pack": "整箱补货数量",
    "dailyDemand": "需求、目标库存、缺货预测", "safetyDays": "目标库存、下单时间",
    "existingSupply": "在途抵扣、净缺口", "leadDays": "目标库存、下单时间",
    "moq": "最低采购数量", "unitCost": "采购金额", "supplierName": "ERP采购单",
    "currency": "采购金额与ERP采购单",
    "warehouse": "ERP采购入库归属", "inspected": "质检次品率", "defective": "质检次品率",
}


def input_state(key, value):
    if value is None or value == "" or (isinstance(value, str) and not value.strip()):
        return "MISSING"
    if key in TEXT_FIELDS:
        if key == "currency":
            import re

            return "READY" if isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) else "INVALID"
        return "READY" if isinstance(value, str) and 0 < len(value.strip()) <= 256 else "INVALID"
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or (key == "pack" and number <= 0):
            return "INVALID"
        if key in {"leadDays", "safetyDays", "inspected", "defective"} and number != number.to_integral_value():
            return "INVALID"
    except (InvalidOperation, ValueError):
        return "INVALID"
    return "READY"


def input_fields(fact):
    manual = (fact.get("manualInputAudit") or {}).get("values", {})
    return [
        {
            "key": key,
            "label": label,
            "unit": unit,
            "value": None if fact.get(key) is None else str(fact[key]),
            "status": input_state(key, fact.get(key)),
            "source": "MANUAL" if key in manual else "QUERY" if key in fact.get("configuredInputs", []) else "SOURCE",
            "required": key not in OPTIONAL_FIELDS,
            "impact": FIELD_IMPACTS[key],
            "type": "text" if key in TEXT_FIELDS else "number",
        }
        for key, (label, unit) in INPUT_FIELDS.items()
    ]


def missing_inputs(fact, *, required_only=True):
    return [field for field in input_fields(fact)
            if field["status"] != "READY" and (not required_only or field["required"])]
