"""Readable, complete record issues from the same rules and frozen query source."""

import re
from commerce_hub.foundation.clock import digest


RESOURCE_LABELS = {
    "purchaseOrders": "采购行", "transportEvents": "运输节点", "documents": "单证",
    "receipts": "收货记录", "qualityInspections": "质检记录", "inventory": "库存记录",
    "transfers": "调拨单", "orders": "订单", "allocations": "订单分配", "packages": "包裹",
    "outbounds": "出库单", "trackingEvents": "物流轨迹", "tickets": "客服工单",
    "returns": "退货单", "refunds": "退款凭据", "voices": "客户反馈", "cohorts": "成熟订单批次",
    "shippingPlans": "发货计划", "shipments": "货件", "fbaDeliveries": "仓库交付",
    "supplierDeliveries": "供应商送货", "invoices": "商业发票", "quality": "商品质量",
}
STAGE_LABELS = {
    "08": "运输与单证", "09": "到仓与质检", "10": "库存管理",
    "11": "订单履约", "12": "配送交付", "13": "客户与售后",
}
FINDING_LABELS = {
    "FBA_RECEIPT_EXCEEDS_SHIPMENT": "接收数量超过实发数量",
    "SUPPLY_RECEIPT_EXCEEDS_PLANNED": "供货接收数量超过计划数量",
    "FBA_SHIPMENT_EXCEEDS_PLANNED": "实发数量超过计划数量",
    "ETA_DELAY": "预计到货时间晚于原计划", "ORDER_ETA_RISK": "预计到货晚于订单承诺时间",
    "DOCUMENT_UNVERIFIED": "所需单证尚未核实", "DOCUMENT_MISSING": "缺少所需单证",
    "SHORT_RECEIPT": "实际收货数量少于采购数量", "OVER_RECEIPT": "实际收货数量超过采购数量",
    "RECEIPT_QUANTITY_CONFLICT": "收货数量口径不一致",
    "RECEIPT_REFERENCE_CONFLICT": "收货记录与采购单关联不一致",
    "QUALITY_QUANTITY_CONFLICT": "质检数量与收货数量不一致",
    "INVENTORY_BUCKET_CONFLICT": "总库存与各类库存数量不平",
    "INVENTORY_SNAPSHOT_CONFLICT": "同一店铺、仓库、批次、时点和单位的库存数量不一致",
    "INVENTORY_SYSTEM_DIFFERENCE": "不同系统记录的库存数量不一致",
    "TRANSFER_QUANTITY_CONFLICT": "调拨计划、发出与接收数量不一致",
    "ALLOCATION_QUANTITY_CONFLICT": "订单数量与分配数量不一致",
    "PACKAGE_QUANTITY_CONFLICT": "包裹计划与实发数量不一致",
    "PACKAGE_REFERENCE_CONFLICT": "包裹与订单的关联不一致",
    "SHIPMENT_QUANTITY_CONFLICT": "出库数量与订单或包裹数量不一致",
    "SHIPMENT_OVERDUE": "已超过承诺发货时间", "DELIVERY_OVERDUE": "已超过承诺交付时间",
    "LOGISTICS_EXCEPTION": "物流节点存在异常", "LOGISTICS_STALLED": "物流轨迹长时间未更新",
    "DELIVERY_STATUS_CONFLICT": "签收状态与客户催单记录不一致",
    "TRACKING_STATUS_CONFLICT": "物流状态存在冲突版本",
    "TRACKING_TIME_CONFLICT": "物流轨迹与出库时间先后关系不一致",
    "REFUND_AUTHORIZATION_EXCEEDED": "累计退款登记金额超过授权金额",
    "REFUND_REVERSAL_CONFLICT": "退款冲正凭据与原交易不一致",
    "REFUND_CURRENCY_CONFLICT": "退款、退货授权与订单的币种不一致",
    "RETURN_QUANTITY_CONFLICT": "退货实收数量超过申请数量",
    "RETURN_ORDER_QUANTITY_CONFLICT": "累计退货数量超过原订单数量",
    "RETURN_STATE_CONFLICT": "退货状态与实际收货或退款记录不一致",
    "VOC_IDENTITY_CONFLICT": "同一客户反馈存在不同内容",
    "DUPLICATE_ID_CONFLICT": "同一记录编号存在多个冲突版本",
    "ORPHAN_REFERENCE": "无法关联到对应的业务单据或商品",
    "FUTURE_EVENT": "记录时间晚于本次查询的数据时间",
    "QUALITY_TREND_UP": "可比成熟订单的质量投诉率上升",
    "VOC_QUALITY_REVIEW_REQUIRED": "客户反馈或成熟订单显示质量问题，需核对商品质量",
}
FIELD_LABELS = {
    "id": "记录编号", "sku": "商品货号", "warehouseId": "仓库", "system": "来源系统",
    "asOf": "库存时点", "stock": "总库存", "reserved": "预留库存", "frozen": "冻结库存",
    "unsellable": "不可售库存", "available": "可售库存", "bucketSemantics": "库存数量口径",
    "unit": "数量单位", "orderedQty": "采购数量", "pendingQty": "待收数量",
    "receivedQty": "实收数量", "acceptedQty": "合格数量", "rejectedQty": "拒收数量",
    "pendingInspectionQty": "待检数量", "eta": "预计到货时间", "previousEta": "原预计到货时间",
    "requiredDocuments": "必需单证", "status": "业务状态", "purchaseId": "采购单关联",
    "documentType": "单证类型", "occurredAt": "发生时间", "node": "运输节点",
    "receiptId": "收货单关联", "inspectedQty": "质检数量", "defectiveQty": "不良数量",
    "fromWarehouseId": "调出仓库", "toWarehouseId": "调入仓库", "quantity": "数量",
    "dispatchedQty": "发出数量", "allocatedQty": "订单分配数量", "orderId": "订单关联",
    "promisedShipAt": "承诺发货时间", "promisedDeliveryAt": "承诺交付时间",
    "packageId": "包裹关联", "shippedQty": "实发数量", "outboundId": "出库单关联",
    "trackingNumber": "物流单号", "carrier": "承运商", "deliveredAt": "签收时间",
    "returnId": "退货单关联", "requestedQty": "退货申请数量", "authorizedAmount": "授权退款金额",
    "amount": "金额", "currency": "币种", "sourceId": "来源编号", "category": "反馈分类",
    "issue": "问题分类", "maturedOrders": "成熟订单数量", "qualityComplaints": "质量投诉数量",
    "matureAt": "订单成熟时间", "periodFrom": "统计开始时间", "periodTo": "统计结束时间",
    "definitionId": "统计口径", "plannedQty": "计划数量", "actualQty": "实际数量",
}
_REF = re.compile(r"\b(" + "|".join(RESOURCE_LABELS) + r")/([^\s,;]+)")


def _gap_message(reason):
    text = str(reason)
    field = text.rsplit(" ", 1)[-1]
    if "missing" in text.lower() or "invalid nonnegative" in text:
        if field in FIELD_LABELS:
            return "缺少或无法核实" + FIELD_LABELS[field]
    lower = text.lower()
    for words, message in (
        (("conflict",), "记录内容或同口径的关联记录不一致"),
        (("future",), "记录时间晚于本次查询的数据时间"),
        (("state", "status"), "业务状态缺失或无法核实"),
        (("currency",), "币种缺失或不一致，无法核对退款金额"),
        (("authorization", "amount"), "退款金额或授权金额无法核实"),
        (("reversal",), "退款冲正缺少匹配的原交易凭据"),
        (("reference", "linked", "link", "unresolved"), "缺少可核实的业务单据或商品关联"),
        (("tracking",), "缺少有效物流轨迹，或轨迹与出库时间不一致"),
        (("deduplication",), "客户反馈缺少用于识别重复记录的信息"),
        (("category", "issue"), "客户反馈的问题分类无法核实"),
        (("period", "mature", "denominator"), "缺少可比的成熟订单数量、统计期间或统计口径"),
        (("exceed",), "业务数量超过对应记录允许的数量"),
        (("outside", "scope"), "记录归属与当前核查范围不一致"),
        (("quantity", "quantities"), "逐商品数量缺失或无法核实"),
    ):
        if any(word in lower for word in words):
            return message
    return "该记录的业务资料不完整，需核对原始单据"


def record_issues(bundle, rules, selected):
    """One row per problem record, with no 200-item report projection limit."""
    index = {
        (resource, str(row.get("id"))): row
        for resource, group in bundle["resources"].items()
        for row in group["records"]
    }
    issues = {}

    def add(resource, identity, stage, message, severity="MEDIUM", sku=None, warehouse=None):
        if stage not in selected:
            return
        key = resource, identity
        source = index.get(key, {})
        item = issues.setdefault(key, {
            "recordId": identity,
            "resource": resource,
            "recordKey": digest([resource, identity]),
            "recordLabel": RESOURCE_LABELS.get(resource, "业务记录") + " " + identity.split(":", 1)[-1],
            "resourceLabel": RESOURCE_LABELS.get(resource, "业务记录"),
            "sku": source.get("sku") or sku,
            "warehouse": source.get("warehouseName") or source.get("warehouseId") or warehouse,
            "stages": set(), "problems": {},
        })
        item["stages"].add(STAGE_LABELS[stage])
        if message not in item["problems"] or severity == "HIGH":
            item["problems"][message] = severity

    for finding in rules["findings"]:
        add(
            finding["subjectType"], str(finding["subjectId"]), finding["stage"],
            FINDING_LABELS.get(finding["code"], "该记录的业务数据存在差异，需核对原始单据"),
            finding["severity"], finding.get("sku"), finding.get("warehouseId"),
        )
    for gap in rules["gaps"]:
        reason = gap["reason"]
        refs = _REF.findall(reason)
        if refs:
            for resource, identity in refs:
                add(resource, identity, gap["stage"], _gap_message(reason))
        elif reason.startswith("SKU "):
            sku = reason.split(" ", 2)[1]
            add("quality", sku, gap["stage"], _gap_message(reason), sku=sku)
    # A missing stable ID still needs an identifiable source row in the query.
    for resource, group in bundle["resources"].items():
        for number, row in enumerate(group["records"], 1):
            if not row.get("id"):
                stage = next((g["stage"] for g in rules["gaps"] if g["resource"] == resource), None)
                if stage:
                    add(resource, "来源第" + str(number) + "行", stage, "缺少记录编号", sku=row.get("sku"))
    result = []
    for key in sorted(issues):
        item = issues[key]
        item["stages"] = sorted(item["stages"])
        item["problems"] = [{"message": message, "severity": severity}
                            for message, severity in sorted(item["problems"].items())]
        result.append(item)
    return result
