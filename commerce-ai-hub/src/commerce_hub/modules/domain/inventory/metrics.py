"""Decimal metric protocol and documented inventory formulas."""

from decimal import Decimal, InvalidOperation

METRIC_KEYS = (
    "stock available reserved frozen unsellable inTransit loss ageDays salesQty "
    "openDemandQty dailyDemand forecastQty coverDays stockoutDate sellThrough turnover "
    "targetStock netGap replenishmentQty replenishmentAmount leadDays safetyDays moq pack "
    "defectRate suggestedOrderDate latestOrderDate"
).split()
FORMULAS = {
    "dailyDemand": "期间已发货销量 / 业务期间天数",
    "forecastQty": "日均销量 × 预测天数；衣服等按件计数时向上取整",
    "coverDays": "当前可用库存 / 期间日均销量",
    "stockoutDate": "库存观察日 + 当前可用库存 / 期间日均销量（向上取整天数，不含在途）",
    "sellThrough": "期间销量 / (期初可售库存 + 期间已确认可售入库)",
    "turnover": "期间销量 / ((期初库存 + 期末库存) / 2)，数量口径、不年化",
    "targetStock": "日均销量 ×（采购交期 + 安全天数）；按件计数时向上取整",
    "netGap": "目标库存减去可售库存，再减去预计售罄前能到货的在途数量；小于零按零计算，件数向上取整",
    "replenishmentQty": "有缺口时，先满足最小起订量，再按每箱件数向上凑整箱",
    "replenishmentAmount": "建议补货数量 × 来源同币种单价",
    "ageDays": "按各批次剩余数量加权计算平均存放天数",
    "defectRate": "来源不良量 / 来源检验量",
    "latestOrderDate": "预计售罄日 - 交期 - 安全天数",
    "suggestedOrderDate": "在最迟下单日前下单；已逾期时建议今天处理",
}
LABELS = dict(
    zip(
        METRIC_KEYS,
        (
            "库存 可用 预留 冻结 不可售 在途 损耗 库龄 期间销量 "
            "待发需求 日均销量 预测销量 覆盖天数 预计售罄日 售罄率 数量周转率 "
            "目标库存 净缺口 建议补货量 建议金额 交期 安全天数 起订量 箱规 不良率 建议下单日 最迟下单日"
        ).split(),
    )
)


def decimal(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (ValueError, InvalidOperation):
        return None


def metric(value=None, *, unit="quantity", status=None, reason=None, refs=(), window=None):
    if isinstance(value, Decimal):
        value = format(value, "f").rstrip("0").rstrip(".") if "." in format(value, "f") else str(value)
    return {
        "value": str(value) if value is not None else None,
        "unit": unit,
        "status": status or ("KNOWN" if value is not None else "MISSING"),
        "reason": reason if reason else (None if value is not None else "来源数据不足"),
        "sourceRefs": list(dict.fromkeys(refs)),
        "window": window,
    }


def definitions():
    return {
        key: {
            "label": LABELS[key],
            "formula": FORMULAS.get(key, "直接采用来源值；未知不填0"),
            "unit": unit_for(key),
        }
        for key in METRIC_KEYS
    }


def unit_for(key):
    if key in ("stockoutDate", "suggestedOrderDate", "latestOrderDate"):
        return "date"
    if key in ("sellThrough", "turnover", "defectRate"):
        return "ratio"
    if key in ("ageDays", "coverDays", "leadDays", "safetyDays"):
        return "days"
    return "currency" if key == "replenishmentAmount" else "quantity"
