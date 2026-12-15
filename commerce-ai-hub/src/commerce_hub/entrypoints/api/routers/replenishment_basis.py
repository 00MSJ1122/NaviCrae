"""Explain saved replenishment calculations in business language."""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def _text(value, places=4):
    if value is None:
        return "未知"
    try:
        n = Decimal(str(value))
        if not n.is_finite():
            return "未知"
        result = format(n.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP), "f")
        return result.rstrip("0").rstrip(".") if "." in result else result
    except (InvalidOperation, ValueError):
        return "未知"


def _number(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def rule_basis(result, evidence, *, inventory_context=None, source_mode=None):
    fields = {f["key"]: f for f in result.get("inputFields", [])}
    metrics = {m["code"]: m for m in result.get("metrics", [])}
    values = {k: v.get("value") if v.get("status") not in {"MISSING", "INVALID"} else None
              for k, v in fields.items()}
    value = lambda k: _text(values.get(k))
    metric = lambda k: _text(metrics.get("replenishment." + k, {}).get("value"))
    numbers = {k: _number(v) for k, v in values.items()}
    number = lambda k: numbers.get(k)
    metric_number = lambda k: _number(metrics.get("replenishment." + k, {}).get("value"))
    refs = [e["id"] for e in evidence]
    basis = []
    source_name = "来源业务资料" if source_mode and source_mode != "erp-readonly" else "ERP 业务资料"
    context = inventory_context or {}
    labels = {"dailyDemand": "日均销量", "leadDays": "采购交期", "safetyDays": "安全库存天数",
              "available": "可售库存", "existingSupply": "有效在途", "moq": "最低起订量",
              "pack": "每箱件数", "unitCost": "采购单价", "currency": "采购币种"}

    def source(key):
        if values.get(key) is None or values.get(key) == "":
            return "尚未提供有效数据"
        kind = fields.get(key, {}).get("source")
        if kind == "MANUAL":
            return "人工补录"
        if kind == "QUERY":
            return "本次扫描设置"
        if kind != "SOURCE":
            return "来源待核实"
        if context and key == "dailyDemand":
            return source_name + "中的期间已发货销量计算"
        if context and key == "existingSupply":
            return source_name + "中的到货资料经核对后计算"
        return source_name

    def missing(keys):
        return "、".join(labels[k] for k in keys
                        if number(k) is None or (k == "pack" and number(k) <= 0))

    demand, lead, safety = number("dailyDemand"), number("leadDays"), number("safetyDays")
    target, gap, quantity = metric_number("target"), metric_number("netGap"), metric_number("orderQuantity")
    available, supply, moq, pack = (number(k) for k in ("available", "existingSupply", "moq", "pack"))
    demand_text = ("不足 0.0001" if demand is not None and 0 < demand < Decimal("0.0001")
                   else value("dailyDemand"))

    sales_explanation = f"本次采用的日均销量约为 {demand_text} 件，这是平均销售速度。" if demand is not None else ""
    if demand is not None and fields.get("dailyDemand", {}).get("source") == "MANUAL":
        sales_explanation = f"本次采用人工补录的日均销量，约为 {demand_text} 件。"
    elif demand is not None and context and fields.get("dailyDemand", {}).get("source") == "SOURCE":
        try:
            days = (date.fromisoformat(context["dateTo"]) - date.fromisoformat(context["dateFrom"])).days + 1
            if days > 0:
                sales_explanation = (
                    f"本次使用 {context['dateFrom']} 至 {context['dateTo']}（共 {days} 天）的已发货销量，"
                    f"将期间销量除以 {days} 天，得到日均销量约 {demand_text} 件。"
                )
        except (KeyError, TypeError, ValueError):
            pass

    def add(title, formula, calculation, inputs, explanation, derived):
        sources = list(dict.fromkeys(source(k) for k in inputs))
        basis.append({"title": title, "formula": formula, "calculation": calculation,
                      "source": "、".join(sources), "evidenceIds": refs,
                      "explanation": explanation,
                      "sourceDetail": "；".join(f"{labels[k]}：{source(k)}" for k in inputs) + f"。{derived}"})

    target_explanation = "目标库存暂无法确定。请先补齐有效的" + (missing(["dailyDemand", "leadDays", "safetyDays"]) or "目标库存计算结果") + "，再判断备货需求。"
    if all(n is not None for n in (demand, lead, safety, target)):
        period = lead + safety
        expected = demand * period
        expected_text = "不足 0.0001" if 0 < expected < Decimal("0.0001") else _text(expected)
        target_explanation = (
            sales_explanation + f"采购到货需要 {value('leadDays')} 天，本次另外预留 {value('safetyDays')} 天安全库存，"
            f"因此需要覆盖 {_text(period)} 天的销售。按这一速度预计售出约 {expected_text} 件；"
            f"衣服按整件备货，向上取整后的目标库存为 {metric('target')} 件。"
        )

    add("需要准备多少库存", "日均销量 ×（采购交期 + 安全天数），按整件向上取整",
        f"{value('dailyDemand')} ×（{value('leadDays')} + {value('safetyDays')}），向上取整 = {metric('target')} 件",
        ["dailyDemand", "leadDays", "safetyDays"], target_explanation,
        "目标库存由系统按上述数据计算，日均销量允许小数，实际备货量按整件计算。")

    gap_explanation = "库存缺口暂无法确定。请先核对" + (missing(["available", "existingSupply"]) or "目标库存和库存缺口计算结果") + "，缺失数据不会按零处理。"
    if all(n is not None for n in (target, available, supply, gap)):
        gap_explanation = (
            f"目标库存为 {metric('target')} 件，当前可售库存为 {value('available')} 件，"
            f"本次已核实、可抵扣的有效在途为 {value('existingSupply')} 件，合计可覆盖 {_text(available + supply)} 件。"
            + (f"扣除后仍缺 {metric('netGap')} 件，因此存在补货需求。" if gap > 0
               else "现有可售库存和有效在途已覆盖目标库存，库存缺口为 0 件，当前无需为此追加补货。")
        )
    add("现有库存是否足够", "目标库存 − 可售库存 − 有效在途，最低为 0",
        f"{metric('target')} − {value('available')} − {value('existingSupply')} → {metric('netGap')} 件",
        ["available", "existingSupply"], gap_explanation,
        "库存缺口由目标库存扣除可售库存与本次有效在途后计算，未核实的在途不作为可抵扣库存。")

    quantity_explanation = "建议补货量暂无法确定。请先核对" + (missing(["moq", "pack"]) or "库存缺口和补货数量计算结果") + "，再生成采购建议。"
    if gap == 0 and quantity == 0:
        quantity_explanation = "当前库存没有缺口，因此建议补货 0 件。最低起订量和整箱采购要求只在存在缺口时调整数量，不会单独触发采购。"
    elif gap is not None and gap > 0 and quantity is not None and moq is not None and pack is not None and pack > 0:
        base = max(gap, moq)
        quantity_explanation = (
            f"实际库存缺口为 {metric('netGap')} 件，"
            + (f"但供应商要求至少采购 {value('moq')} 件，因此先按 {value('moq')} 件考虑。" if moq > gap
               else f"已达到最低起订量 {value('moq')} 件，因此先按缺口 {metric('netGap')} 件考虑。")
        )
        boxes = quantity / pack
        if boxes == boxes.to_integral_value():
            quantity_explanation += (
                f"每箱 {value('pack')} 件，"
                + (f"{metric('orderQuantity')} 件正好是 {_text(boxes)} 箱，无需再加量，" if base == quantity
                   else f"需要向上凑整到 {_text(boxes)} 箱，")
            )
        else:
            quantity_explanation += f"结合每箱 {value('pack')} 件的采购条件，"
        quantity_explanation += f"最终建议补货 {metric('orderQuantity')} 件。"
        if quantity > gap:
            reason = "最低起订量和整箱采购要求" if moq > gap else "整箱采购要求"
            quantity_explanation += f"比实际缺口多出的 {_text(quantity - gap)} 件来自{reason}，并不是额外的销量预测。"
    add("为什么建议补这个数量", "缺口大于 0 时，取净缺口与最低起订量中的较大值，再按箱规向上取整；否则为 0",
        f"净缺口 {metric('netGap')} 件；起订量 {value('moq')} 件；每箱 {value('pack')} 件 → 建议 {metric('orderQuantity')} 件",
        ["moq", "pack"], quantity_explanation,
        "建议补货量是系统在库存缺口基础上，结合起订量和装箱要求计算的结果。")
    currency = values.get("currency") or result.get("action", {}).get("currency") or "币种未提供"
    currency = {"CNY": "人民币", "USD": "美元", "EUR": "欧元", "GBP": "英镑", "JPY": "日元"}.get(currency, currency)
    amount_explanation = "采购金额暂无法确定。请核对建议补货量、采购单价和币种，数据齐全后才能计算本次商品采购金额。"
    if (quantity is not None and number("unitCost") is not None
            and metric_number("draftAmount") is not None and values.get("currency")):
        amount_explanation = (
            f"建议采购 {metric('orderQuantity')} 件，按每件 {value('unitCost')} {currency}的采购单价，"
            f"预计商品采购金额为 {_text(metric_number('draftAmount'), 2)} {currency}。"
            "该金额由建议数量乘以单价得出，尚未计入税费、运费和其他费用。"
        )
    add("这次采购预计花费多少", "建议补货量 × 同币种采购单价（未含税费、运费及其他费用）",
        f"{metric('orderQuantity')} × {value('unitCost')} = {metric('draftAmount')} {currency}",
        ["unitCost", "currency"], amount_explanation,
        "采购金额为系统测算值，税费、运费和其他费用在处理采购建议时另行确认。")
    daily = result.get("daily", [])
    shortage = next((r["day"] for r in daily if r["isShortage"]), None)
    if daily:
        projection_explanation = "预测数据所需的可售库存或日均销量尚未齐全，请核对后重新测算。"
        if available is not None and demand is not None:
            projection_explanation = (
                f"逐日余量从当前可售库存 {value('available')} 件出发，按日均约 {demand_text} 件的销售速度预测未来 {len(daily)} 天。"
                "先把累计预计销量向上取为整件，再分配到每天，因此日均销量不足 1 件时，并不代表每天都会卖出 1 件。"
            )
            inflows = [_number(r.get("inflow")) for r in daily]
            if all(n is not None for n in inflows):
                total_inflow = sum(inflows, Decimal(0))
                projection_explanation += (
                    "本次图中未计入在途到货，也未加入这条新补货建议。" if total_inflow == 0
                    else f"图中列明的到货共 {_text(total_inflow)} 件，已按到货日计入余量；尚未计入这条新补货建议。"
                )
            else:
                projection_explanation += "逐日到货数量未完整提供，请先核对到货记录。"
            projection_explanation += (f"测算显示第 {shortage} 天首次出现缺口。" if shortage is not None
                                       else "按以上条件，预测期内未出现缺口。")
            if shortage is not None and lead is not None and Decimal(shortage) < lead:
                projection_explanation += f"这早于 {value('leadDays')} 天的正常采购交期，到货前仍有断货风险，可评估加急或调拨。"
        add("逐日余量说明了什么", "累计需求向上取整为整件，再逐日分配；余量 = 前日余量 + 当日到货 − 当日整件需求",
            f"预测 {len(daily)} 天；日均需求 {value('dailyDemand')} 件；" +
            (f"第 {shortage} 天首次出现缺口。" if shortage is not None else "预测期内未出现缺口。"),
            ["dailyDemand", "available"], projection_explanation,
            "逐日余量来自本次保存的逐日预测表，属于按当前销售速度测算的结果，实际销售与到货可能变化。")
    return basis
