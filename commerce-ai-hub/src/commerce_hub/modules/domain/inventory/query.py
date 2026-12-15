"""Scope-preserving pure multidimensional inventory query."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING
from zoneinfo import ZoneInfo

from commerce_hub.modules.domain.metrics.replenishment import order_quantity, whole_pieces
from .metrics import METRIC_KEYS, decimal, definitions, metric, unit_for


def _day(value):
    if not value:
        return None
    text = str(value)
    if len(text) == 10:
        return date.fromisoformat(text)
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return stamp.astimezone(ZoneInfo("Asia/Shanghai")).date() if stamp.tzinfo else None


def _same_instant(left, right):
    if not left or not right:
        return False
    a = datetime.fromisoformat(left.replace("Z", "+00:00"))
    b = datetime.fromisoformat(right.replace("Z", "+00:00"))
    return a.tzinfo is not None and b.tzinfo is not None and a == b


def _calendar_shift(day, days):
    """Reject out-of-calendar dates without overflowing the whole query."""
    if day is None or days is None:
        return None
    count = int(days)
    if count < (date.min - day).days or count > (date.max - day).days:
        return None
    return day + timedelta(days=count)


def _same_batch_snapshot(batch, inventory):
    if batch.get("id") != inventory.get("id"):
        return False
    if any(batch.get(k) is not None or inventory.get(k) is not None
           for k in ("revision", "ledgerVersion")):
        return all(batch.get(k) is not None and inventory.get(k) is not None
                   and str(batch[k]) == str(inventory[k]) for k in ("revision", "ledgerVersion"))
    return _same_instant(batch.get("asOf"), inventory.get("asOf"))


def _key(row):
    return row.get("sku"), row.get("warehouseId"), row.get("storeId")


def _group(bundle, name):
    return bundle.get("resources", {}).get(name, {})


def _complete(group):
    return group.get("status") == "AVAILABLE" and group.get("coverage") == "COMPLETE"


def _dedup(records):
    seen = {}
    conflict = False
    for row in records:
        identifier = row.get("id")
        if not identifier:
            conflict = True
        elif identifier in seen and seen[identifier] != row:
            conflict = True
        else:
            seen[identifier] = row
    return list(seen.values()), conflict


def _sum(records, field):
    values = [decimal(row.get(field)) for row in records]
    return sum(values, Decimal(0)) if all(v is not None for v in values) else None


def _row(bundle, query, product, key, indexed, conflicts):
    sku, warehouse, store = key
    from commerce_hub.modules.domain.data_quality import scope_key

    completion = bundle.get("manualCompletions", {}).get(scope_key(sku, store, warehouse), {})
    manual = completion.get("values", {})
    product = {**product, **{k: v for k, v in manual.items()
                            if k in {"leadDays", "moq", "pack", "unitCost", "supplierName", "currency"}}}
    first, last = _day(query["dateFrom"]), _day(query["dateTo"])
    days = Decimal((last - first).days + 1)
    window = {"fromDate": query["dateFrom"], "toDate": query["dateTo"]}
    observed = _day(bundle.get("stockObservedAt") or bundle["capturedAt"])
    metrics = {k: metric(unit=unit_for(k)) for k in METRIC_KEYS}
    risks, advice = [], []

    def put(name, value, refs=(), status=None, reason=None, period=False, unit=None):
        metrics[name] = metric(
            value,
            unit=unit or unit_for(name),
            refs=refs,
            status=status,
            reason=reason,
            window=window if period else None,
        )

    def records(name):
        return indexed[name].get(key, [])

    def total(name, field, *, empty_zero=False, period=False):
        source = _group(bundle, name)
        rows = records(name)
        if period:
            if any(_day(r.get("occurredAt")) is None for r in rows):
                return None, "MISSING", [r["id"] for r in rows]
            rows = [r for r in rows if first <= _day(r["occurredAt"]) <= last]
        if key in conflicts[name]:
            return None, "CONFLICT", [r["id"] for r in rows]
        manually_confirmed = name == "inventory" and bool(rows) and all(r.get("manualConfirmed") for r in rows)
        if not (_complete(source) or manually_confirmed) or not rows and not empty_zero:
            return None, "MISSING", [r["id"] for r in rows]
        return _sum(rows, field), None, [r["id"] for r in rows]

    inventory = records("inventory")
    inventory_refs = [r["id"] for r in inventory]
    units = {r.get("unit") for r in inventory}
    unit = next(iter(units)) if len(units) == 1 and None not in units else None
    unit_conflict = len(units) > 1
    for field in ("stock", "available", "reserved", "frozen", "unsellable", "inTransit"):
        value, status, refs = total("inventory", field)
        put(
            field,
            None if unit_conflict else value,
            refs,
            "CONFLICT" if unit_conflict else status,
            "库存批次数量单位不一致，不能合计" if unit_conflict else None,
        )
        if field in manual:
            put(field, Decimal(str(manual[field])), ["manual:" + completion["scopeKey"]])
    stock, available = decimal(metrics["stock"]["value"]), decimal(metrics["available"]["value"])
    sales = records("sales")
    sales_refs = [r["id"] for r in sales]
    sales_complete = (
        _complete(_group(bundle, "sales"))
        or bool(sales)
        and all(r.get("coverage") == "COMPLETE" for r in sales)
    )
    sales_complete = sales_complete and all(
        r.get("coverage") != "PARTIAL"
        and r.get("fromDate") == query["dateFrom"]
        and r.get("toDate") == query["dateTo"]
        for r in sales
    )
    sales_complete = sales_complete and window == bundle.get("salesWindow") and not unit_conflict
    sales_status = "CONFLICT" if key in conflicts["sales"] else None
    sales_complete = sales_complete and sales_status is None and warehouse is not None and store is not None
    for field, output in (("soldQty", "salesQty"), ("openDemandQty", "openDemandQty")):
        put(output, _sum(sales, field) if sales_complete else None, sales_refs, sales_status,
            None if sales_complete else "ERP 未提供该店仓 SKU 所选期间的完整销量与待发需求；请核对销售事实和期间覆盖", period=True)
    sold = decimal(metrics["salesQty"]["value"])
    daily = sold / days if sold is not None else None
    if "dailyDemand" in manual:
        daily = Decimal(str(manual["dailyDemand"]))
    put("dailyDemand", daily, sales_refs, reason=None if daily is not None else "期间销量不完整，日均销量无法计算", period=True)
    put(
        "forecastQty",
        whole_pieces(daily * Decimal(query.get("forecastDays", 30))) if daily is not None and unit in {"piece", "件", "set", "carton"} else daily * Decimal(query.get("forecastDays", 30)) if daily is not None else None,
        sales_refs,
        "ESTIMATED" if daily is not None else None,
        period=True,
    )
    cover = available / daily if available is not None and daily else None
    put("coverDays", cover, inventory_refs + sales_refs,
        "NOT_APPLICABLE" if daily == 0 else "ESTIMATED" if cover is not None else "UNCOMPUTABLE",
        "期间零销量，不推算库存覆盖天数，无需补录" if daily == 0 else
        "可用库存或期间销量不足，无法计算覆盖天数" if cover is None else None)
    stockout = (
        _calendar_shift(observed, cover.to_integral_value(rounding=ROUND_CEILING))
        if cover is not None
        else None
    )
    put(
        "stockoutDate",
        stockout,
        inventory_refs + sales_refs,
        "NOT_APPLICABLE" if daily == 0 else "ESTIMATED" if stockout is not None else "UNCOMPUTABLE",
        "期间零销量，不推算售罄日期，无需补录"
        if daily == 0
        else "超出支持的日期范围"
        if cover is not None and stockout is None
        else None,
    )

    lead = decimal(
        query.get("leadDaysOverride")
        if query.get("leadDaysOverride") is not None
        else product.get("leadDays")
    )
    safety = Decimal(str(manual.get("safetyDays", query.get("safetyDays", 7))))
    moq, pack = decimal(product.get("moq")), decimal(product.get("pack"))
    for name, value in (("leadDays", lead), ("safetyDays", safety), ("moq", moq), ("pack", pack)):
        refs = (
            ["query:safetyDays"]
            if name == "safetyDays"
            else ["query:leadDaysOverride"]
            if name == "leadDays" and query.get("leadDaysOverride") is not None
            else [product.get("id")]
        )
        put(name, value, refs, reason=None if value is not None else "ERP 商品主档缺少" + definitions()[name]["label"])
    target = daily * (lead + safety) if daily is not None and lead is not None else None
    if target is not None and unit in {"piece", "件", "set", "carton"}:
        target = whole_pieces(target)
    put("targetStock", target, sales_refs + [product.get("id")], "ESTIMATED" if target is not None else None)

    qualified = Decimal(0)
    arrivals_complete = _complete(_group(bundle, "arrivals")) and key not in conflicts["arrivals"]
    arrivals = records("arrivals")
    for arrival in arrivals:
        if arrival.get("status", "").upper() not in ("CONFIRMED", "IN_TRANSIT", "SHIPPED", "APPROVED"):
            if arrival.get("status", "").upper() not in ("CANCELLED", "CANCELED", "RECEIVED", "COMPLETED"):
                arrivals_complete = False
            continue
        eta, quantity = _day(arrival.get("eta")), decimal(arrival.get("quantity"))
        if eta is None or quantity is None:
            arrivals_complete = False
        if eta is None:
            risks.append("UNKNOWN_ARRIVAL_ETA")
        elif stockout is not None and eta > stockout:
            risks.append("LATE_ARRIVAL")
        elif eta < observed:
            risks.append("OVERDUE_ARRIVAL")
        elif quantity is not None and (stockout is None and daily == 0 or stockout and eta <= stockout):
            qualified += quantity
    if "existingSupply" in manual:
        qualified = Decimal(str(manual["existingSupply"]))
        arrivals_complete = True
        put("inTransit", qualified, ["manual:" + completion["scopeKey"]],
            reason="人工确认该店仓可用于本次补货的有效在途，依据随审批冻结")
    elif arrivals_complete:
        put("inTransit", _sum(arrivals, "quantity"), [r["id"] for r in arrivals])
    gap = (
        max(target - available - qualified, Decimal(0))
        if target is not None and available is not None
        else None
    )
    conditional_reason = (
        "未扣减未核验在途，需核验后调整，仅计划建议不可执行" if not arrivals_complete else None
    )
    if not arrivals_complete:
        # Partial or unavailable arrival data cannot prove any credit against demand.
        gap = max(target - available, Decimal(0)) if target is not None and available is not None else None
    put(
        "netGap",
        gap,
        inventory_refs + sales_refs + [r["id"] for r in arrivals],
        "ESTIMATED" if gap is not None else None,
        conditional_reason,
    )
    qty = (
        order_quantity(gap, moq, pack) if gap is not None and moq is not None and pack and pack > 0 else None
    )
    put(
        "replenishmentQty",
        qty,
        [product.get("id")],
        "ESTIMATED" if qty is not None else None,
        conditional_reason,
    )
    cost = decimal(product.get("unitCost"))
    amount = qty * cost if qty is not None and cost is not None and product.get("currency") else None
    put(
        "replenishmentAmount",
        amount,
        [product.get("id")],
        "ESTIMATED" if amount is not None else None,
        unit=product.get("currency") or "currency",
    )
    latest = _calendar_shift(stockout, -(lead + safety)) if lead is not None else None
    date_status = "NOT_APPLICABLE" if daily == 0 else "ESTIMATED" if latest else "UNCOMPUTABLE"
    date_reason = ("期间零销量，不推算下单日期，无需补录" if daily == 0 else
                   "预计售罄日或采购交期不可用，无法推算下单日期" if latest is None else None)
    put("latestOrderDate", latest, sales_refs + [product.get("id")], date_status, date_reason)
    put(
        "suggestedOrderDate",
        max(latest, observed) if latest else None,
        sales_refs,
        date_status,
        date_reason,
    )
    if latest and latest < observed:
        risks.append("ORDER_OVERDUE")

    batches = records("batches")
    ages = []
    for batch in batches:
        age = decimal(batch.get("ageDays"))
        if age is None and batch.get("receivedAt") and not batch.get("sourceReason"):
            age = Decimal((observed - _day(batch["receivedAt"])).days)
        remaining = decimal(batch.get("remainingQty"))
        if remaining is None or remaining > 0 and (age is None or age < 0):
            ages = []
            break
        ages.append((remaining, age or Decimal(0)))
    age_value = (
        sum((q * age for q, age in ages), Decimal(0)) / stock
        if stock
        and ages
        and sum((q for q, _ in ages), Decimal(0)) == stock
        and _complete(_group(bundle, "batches"))
        and key not in conflicts["batches"]
        and (
            bundle.get("sourceMode") != "erp-readonly"
            or (
                {r["id"] for r in batches} == {r["id"] for r in inventory}
                and all(_same_batch_snapshot(r, next(i for i in inventory if i["id"] == r["id"]))
                        for r in batches)
                if any(r.get(k) is not None for r in batches + inventory
                       for k in ("revision", "ledgerVersion"))
                else all(r.get("asOf") and all(_same_instant(r["asOf"], i.get("asOf"))
                                               for i in inventory) for r in batches)
            )
        )
        else None
    )
    age_reason = None
    if age_value is None:
        age_reason = ("当前无库存，库龄不适用" if stock == 0 else
                      "ERP 批次未提供真实入库流水，无法确定库龄" if not ages or any(r.get("sourceReason") for r in batches) else
                      "批次剩余量与库存不一致，或记录版本、库存流水版本未对齐；请重新查询核验")
    put("ageDays", age_value, [r["id"] for r in batches],
        "NOT_APPLICABLE" if stock == 0 else None, age_reason)

    for resource, output in (("losses", "loss"),):
        value, status, refs = total(resource, "quantity", empty_zero=True, period=True)
        invalid = any(
            r.get("status", "").upper() not in ("CONFIRMED", "POSTED", "COMPLETED")
            for r in records(resource)
            if r.get("occurredAt") and first <= _day(r["occurredAt"]) <= last
        )
        put(output, value if not invalid else None, refs, status, period=True)
    history = records("history")

    def endpoint(day, closing=False):
        matches = []
        for row in history:
            raw = row.get("asOf", "")
            if _day(raw) != day:
                continue
            # Date-only records represent the documented daily opening/closing endpoint.
            if len(raw) > 10:
                clock = (
                    datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    .astimezone(ZoneInfo("Asia/Shanghai"))
                    .time()
                )
                if closing and (clock.hour, clock.minute) != (23, 59):
                    continue
                if not closing and (clock.hour, clock.minute, clock.second) != (0, 0, 0):
                    continue
            matches.append(row)
        if len(matches) != 1 or matches[0].get("unit") != unit or unit is None:
            return None
        return matches[0]

    opening, closing = endpoint(first), endpoint(last, True)
    history_ok = _complete(_group(bundle, "history")) and key not in conflicts["history"]
    history_refs = [r["id"] for r in history]
    inbounds = [
        r for r in records("inbounds") if r.get("occurredAt") and first <= _day(r["occurredAt"]) <= last
    ]
    inbound_ok = (
        _complete(_group(bundle, "inbounds"))
        and key not in conflicts["inbounds"]
        and all(_day(r.get("occurredAt")) is not None for r in records("inbounds"))
        and all(
            r.get("status", "").upper() in ("CONFIRMED", "SELLABLE", "POSTED", "COMPLETED") for r in inbounds
        )
    )
    inbound = _sum(inbounds, "quantity") if inbound_ok else None
    opening_available = decimal(opening.get("available")) if opening and history_ok else None
    denominator = (
        opening_available + inbound if opening_available is not None and inbound is not None else None
    )
    history_reason = "；".join(dict.fromkeys(r["reason"] for r in (opening, closing) if r and r.get("reason"))) or None
    put(
        "sellThrough",
        sold / denominator if sold is not None and denominator else None,
        sales_refs + history_refs + [r["id"] for r in inbounds],
        "NOT_APPLICABLE" if sold is not None and denominator == 0 else "ESTIMATED" if history_reason and sold is not None and denominator else None,
        "期初可售库存与期间可售入库均为零，售罄率不适用，无需补录"
        if sold is not None and denominator == 0 else history_reason,
        period=True,
    )
    start_stock = decimal(opening.get("stock")) if opening and history_ok else None
    end_stock = decimal(closing.get("stock")) if closing and history_ok else None
    average = (start_stock + end_stock) / 2 if start_stock is not None and end_stock is not None else None
    put(
        "turnover",
        sold / average if sold is not None and average else None,
        sales_refs + history_refs,
        "NOT_APPLICABLE" if sold is not None and average == 0 else "ESTIMATED" if history_reason and sold is not None and average else None,
        "期初与期末平均库存为零，数量周转率不适用，无需补录"
        if sold is not None and average == 0 else history_reason,
        period=True,
    )
    quality = records("quality")
    inspected = _sum(quality, "inspectedQty") if _complete(_group(bundle, "quality")) else None
    defects = _sum(quality, "defectiveQty") if _complete(_group(bundle, "quality")) else None
    # An empty quality resource does not prove an inspection of zero pieces.
    if not quality:
        inspected = defects = None
    if "inspected" in manual:
        inspected = Decimal(str(manual["inspected"]))
    if "defective" in manual:
        defects = Decimal(str(manual["defective"]))
    if inspected is not None and defects is not None and defects > inspected:
        defects = None
    put(
        "defectRate",
        defects / inspected
        if inspected and defects is not None and key not in conflicts["quality"]
        else None,
        [r["id"] for r in quality],
        "NOT_APPLICABLE" if inspected == 0 and defects == 0 and key not in conflicts["quality"] else None,
        "当前检验数量为零，无有效质检样本，不计算不良率；采购前仍须核验质量"
        if inspected == 0 and defects == 0 and key not in conflicts["quality"] else None,
    )
    if product.get("metadataConflicts"):
        risks.append("PRODUCT_METADATA_CONFLICT")
        advice.append("产品资料存在冲突，字段保持未知：" + ", ".join(product["metadataConflicts"]))
    if any(r.get("blocked") for r in quality):
        risks.append("QUALITY_BLOCKED")
        advice.append("质量已阻断，暂停采购；数量仅为库存测算，质量解除并完成审批前不可执行。")
    if available == 0 and (
        (daily is not None and daily > 0) or (decimal(metrics["openDemandQty"]["value"]) or Decimal(0)) > 0
    ):
        risks.append("STOCKOUT")
    if cover is not None and lead is not None and cover < lead:
        risks.append("STOCKOUT_BEFORE_LEAD")
    if gap is not None and gap > 0:
        risks.append("NET_GAP")
    if age_value is not None and age_value >= 90:
        risks.append("AGED_STOCK")
    if cover is not None and lead is not None and cover > max(Decimal(90), (lead + safety) * 3):
        risks.append("OVERSTOCK")
    if available is None or daily is None:
        risks.append("REQUIRED_SOURCE_MISSING")
    level = (
        "DANGER"
        if {"STOCKOUT", "STOCKOUT_BEFORE_LEAD", "QUALITY_BLOCKED"} & set(risks)
        else "REPLENISH"
        if "NET_GAP" in risks
        else "UNKNOWN"
        if "REQUIRED_SOURCE_MISSING" in risks
        else "WATCH"
        if risks
        else "NORMAL"
    )
    if gap is not None and gap > 0:
        quantity_unit = {"piece": "件", "件": "件", "set": "套", "carton": "箱"}.get(unit, unit or "")

        def quantity_text(value):
            return f"{metric(value)['value']} {quantity_unit}".strip()

        message = f"当前净缺口 {quantity_text(gap)}。"
        if qty is not None:
            message += (f"按起订量 {quantity_text(moq)}、箱规 {quantity_text(pack)}，"
                        f"建议补货 {quantity_text(qty)}。")
        missing = []
        if not str(product.get("supplierName") or "").strip():
            missing.append("供应商")
        if moq is None:
            missing.append("起订量")
        if pack is None or pack <= 0:
            missing.append("箱规")
        if product.get("metadataConflicts"):
            message += "请先解决产品资料冲突，再核验补货计划。"
        elif missing:
            message += "请先补齐" + "、".join(missing) + "，完成质量核验和审批后安排补货。"
        elif "QUALITY_BLOCKED" in risks:
            message += "质量阻断解除并审批通过后再安排补货。"
        elif metrics["defectRate"]["value"] is None:
            message += "完成质量核验并审批通过后安排补货。"
        elif conditional_reason:
            message += "核实在途供应并审批通过后安排补货。"
        else:
            message += f"供应商：{product['supplierName']}；已关联质检数据，审批通过后安排补货。"
        advice.append(message)
    if "LATE_ARRIVAL" in risks:
        advice.append("存在晚于当前库存预计售罄日的到货，不能消除提前缺货。")
    if level == "UNKNOWN":
        advice.append("缺少完整库存或需求来源，暂不能形成可执行补货建议。")
    if conditional_reason:
        advice.append(conditional_reason)
    if metrics["defectRate"]["value"] is None:
        advice.append("暂无有效质检样本，建议为只读计划，采购前须核验质量。" if inspected == 0 and defects == 0 else "质量来源不足，建议为只读计划，采购前须核验质量。")
    warehouse_names = {r["id"]: r.get("name") for r in _group(bundle, "warehouses").get("records", [])}
    if unit:
        for name, item in metrics.items():
            if unit_for(name) == "quantity":
                item["unit"] = unit
    return {
        "id": "|".join(str(v or "") for v in key),
        "sku": sku,
        "productId": product.get("productId"),
        "productName": product.get("productName"),
        "variantName": product.get("variantName"),
        "color": product.get("color"),
        "size": product.get("size"),
        "warehouseId": warehouse,
        "warehouseName": manual.get("warehouse") or warehouse_names.get(warehouse),
        "storeId": store,
        "storeName": bundle.get("storeNames", {}).get(store),
        "supplierName": product.get("supplierName"),
        "unitCost": product.get("unitCost"),
        "quantityUnit": unit,
        "currency": product.get("currency"),
        "inspected": str(inspected) if inspected is not None else None,
        "defective": str(defects) if defects is not None else None,
        "manualInputAudit": completion or None,
        "eligibleSupply": str(qualified) if arrivals_complete else None,
        "metrics": metrics,
        "gaps": [f"{k}: {m['reason']}" for k, m in metrics.items() if m["value"] is None and m["status"] != "NOT_APPLICABLE"],
        "riskCodes": list(dict.fromkeys(risks)),
        "riskLevel": level,
        "advice": advice,
        "salesNote": next((r["reason"] for r in sales if "演示补齐" in str(r.get("reason") or "")), None),
        "sourceDataAsOf": bundle.get("stockObservedAt"),
        "sourceCoverage": {
            n: {
                "status": _group(bundle, n).get("status", "UNAVAILABLE"),
                "coverage": _group(bundle, n).get("coverage", "PARTIAL"),
                "reason": _group(bundle, n).get("reason"),
            }
            for n in indexed
        },
    }


def query_inventory(bundle: dict, query: dict, *, incomplete_only: bool = False, paginate: bool = True) -> dict:
    """Return stable warehouse/store rows; summary is over all matching rows before paging."""
    first, last = _day(query["dateFrom"]), _day(query["dateTo"])
    if first > last or not 1 <= (last - first).days + 1 <= 365:
        raise ValueError("business period must span 1..365 days")
    if not 1 <= query.get("forecastDays", 30) <= 90 or not 0 <= query.get("safetyDays", 7) <= 30:
        raise ValueError("invalid policy horizon")
    stores = set(bundle["storeIds"])
    if query.get("storeIds"):
        stores &= set(query["storeIds"])
    indexed, conflicts = {}, {}
    for name in ("inventory", "sales", "arrivals", "batches", "losses", "history", "inbounds", "quality"):
        index = defaultdict(list)
        bad: set[tuple] = set()
        raw = _group(bundle, name).get("records", [])
        by_id = defaultdict(list)
        for record in raw:
            by_id[record.get("id")].append(record)
        for copies in by_id.values():
            rows, conflict = _dedup(copies)
            if conflict:
                bad.update(_key(r) for r in copies)
                rows = copies
            for record in rows:
                if record.get("storeId") in stores:
                    index[_key(record)].append(record)
        indexed[name], conflicts[name] = index, bad
    products = _group(bundle, "products").get("records", [])
    by_sku = defaultdict(list)
    for product in products:
        by_sku[product["sku"]].append(product)
    for sku in {key[0] for index in indexed.values() for key in index if key[0]} - set(by_sku):
        by_sku[sku].append(
            {
                "id": "missing-catalog:" + sku,
                "sku": sku,
                "productId": "sku:" + sku,
                "productName": "产品资料缺失",
                "variantName": sku,
                "color": None,
                "size": None,
            }
        )
    store_bundles = {}
    for sid, context in bundle.get("storeContexts", {}).items():
        store_bundles[sid] = {
            **bundle,
            **context,
            "resources": {
                n: {**g, **context.get("resources", {}).get(n, {})}
                for n, g in bundle.get("resources", {}).items()
            },
        }
    rows = []
    for sku, variants in by_sku.items():
        product = dict(variants[0])
        conflicting = []
        for field in {k for v in variants for k in v} - {"id", "sku"}:
            if len({str(v.get(field)) for v in variants}) > 1:
                conflicting.append(field)
                product[field] = None
        product["metadataConflicts"] = sorted(conflicting)
        if any(
            query.get(q) and product.get(p) not in query[q]
            for q, p in (("skus", "sku"), ("productIds", "productId"), ("colors", "color"), ("sizes", "size"))
        ):
            continue
        term = query.get("productName", "").strip().casefold()
        if (
            term
            and term
            not in " ".join(str(product.get(k) or "") for k in ("sku", "productName", "variantName")).casefold()
        ):
            continue
        keys = {k for index in indexed.values() for k in index if k[0] == sku}
        if not keys and stores:
            keys = {(sku, None, store) for store in stores}
        for key in sorted(keys, key=lambda k: tuple(str(v or "") for v in k)):
            rows.append(_row(store_bundles.get(key[2], bundle), query, product, key, indexed, conflicts))
    selected_warehouses = set(query.get("warehouseIds", []))
    main = [r for r in rows if not selected_warehouses or r["warehouseId"] in selected_warehouses]
    if query.get("riskOnly"):
        main = [r for r in main if r["riskLevel"] != "NORMAL"]
    if incomplete_only:
        from commerce_hub.modules.domain.data_quality import issues_for_fact, row_fact

        main = [r for r in main if issues_for_fact(row_fact(r))]
    main.sort(
        key=lambda r: (str(r["productId"] or r["sku"]), str(r["color"] or ""), str(r["size"] or ""), r["id"])
    )
    matching_skus = {r["sku"] for r in main}
    page, page_size = query.get("page", 1), query.get("pageSize", 200)
    if page < 1 or not 1 <= page_size <= 500:
        raise ValueError("invalid pagination")
    page_rows = main[(page - 1) * page_size : page * page_size] if paginate else main
    page_skus = {r["sku"] for r in page_rows}
    related = [
        r
        for r in rows
        if selected_warehouses and r["warehouseId"] not in selected_warehouses and r["sku"] in page_skus
    ]
    page, page_size = query.get("page", 1), query.get("pageSize", 200)
    if page < 1 or not 1 <= page_size <= 500:
        raise ValueError("invalid pagination")
    summary_metrics = {}
    for name in (
        "stock",
        "available",
        "reserved",
        "frozen",
        "unsellable",
        "inTransit",
        "loss",
        "salesQty",
        "openDemandQty",
        "forecastQty",
        "targetStock",
        "netGap",
        "replenishmentQty",
    ):
        values = [decimal(r["metrics"][name]["value"]) for r in main]
        units = {r["metrics"][name]["unit"] for r in main}
        same_unit = len(units) <= 1
        known = all(v is not None for v in values) and same_unit
        summary_metrics[name] = metric(
            sum(values, Decimal(0)) if known else None,
            status="ESTIMATED"
            if known and any(r["metrics"][name]["status"] == "ESTIMATED" for r in main)
            else None,
            refs=[ref for r in main for ref in r["metrics"][name]["sourceRefs"]],
            unit=next(iter(units)) if same_unit and units else "quantity",
            reason=None if same_unit else "数量单位不同，不能跨单位合计",
        )
    return {
        "rows": page_rows,
        "relatedRows": related,
        "pagination": {
            "page": page,
            "pageSize": page_size,
            "totalRows": len(main),
            "totalSkus": len(matching_skus),
            "hasMore": page * page_size < len(main),
        },
        "summary": {
            "metrics": summary_metrics,
            "rowCount": len(main),
            "skuCount": len(matching_skus),
            "riskCounts": {
                level: sum(r["riskLevel"] == level for r in main)
                for level in ("DANGER", "REPLENISH", "WATCH", "UNKNOWN", "NORMAL")
            },
        },
        "source": {
            k: bundle.get(k)
            for k in (
                "sourceMode",
                "datasetKind",
                "stockObservedAt",
                "capturedAt",
                "salesWindow",
                "notices",
                "catalogScopeStoreIds",
                "stockObservationRange",
            )
        }
        | {
            "resources": {
                n: {k: g.get(k) for k in ("status", "coverage", "reason")}
                for n, g in bundle.get("resources", {}).items()
            }
        },
        "metricDefinitions": definitions(),
    }
