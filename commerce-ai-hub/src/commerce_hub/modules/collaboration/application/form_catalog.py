"""Allowlisted form contracts and deterministic field validation, without numeric defaults."""

from datetime import date
from decimal import Decimal
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.erp_normalization import integer, number


def field(key, label, kind="text", required=False, options=None):
    return {"key": key, "label": label, "kind": kind, "required": required, "options": options or []}


SKU_LINES = [field("sku", "商品货号", required=True), field("quantity", "数量", "positive", True)]
QC_LINES = [field("sku", "商品货号", required=True), field("available_qty", "良品数", "integer", True),
            field("defective_qty", "次品数", "integer", True)]
COUNT_LINES = [field("inventory_id", "库存批次编号", "positive", True),
               field("good", "实盘良品数", "integer", True), field("defective", "实盘次品数", "integer", True)]
WAREHOUSE = field("warehouse_name", "仓库", required=True)
REASON = field("reason", "业务原因", required=True)


def definition(label, resource, fields, *, sources=(), lines=None, shared=True, effect="仅生成ERP单据，不确认库存过账", mode="create"):
    return {"label": label, "resource": resource, "fields": fields, "lineFields": lines or [],
            "sources": list(sources), "shared": shared, "effect": effect, "mode": mode}


CATALOG = {
    "INBOUND_ORDER": definition("签收入库单", "inbound-orders", [WAREHOUSE,
        field("receipt_no", "签收凭证编号", required=True),
        field("type", "ERP入库类型代码", "integer", True), field("purchase_order_sn", "关联采购单号", required=True),
        field("supplier_name", "供应商", required=True), field("tracking_no", "运单号"),
        field("purchase_unit_price", "采购单价", "decimal"), field("freight", "运费", "decimal"),
        field("other_fee", "其他费用", "decimal"), field("remark", "备注")],
        sources=("purchase-orders", "supplier-deliveries"), lines=SKU_LINES),
    "OUTBOUND_ORDER": definition("出库单", "outbound-orders", [WAREHOUSE, REASON],
        sources=("outbound-orders",), lines=SKU_LINES),
    "TRANSFER_ORDER": definition("调拨单", "outbound-orders", [WAREHOUSE,
        field("to_warehouse_name", "调入仓库", required=True), REASON], sources=("outbound-orders",), lines=SKU_LINES),
    "SHIPPING_PLAN": definition("发货计划 / 头程物流单", "shipping-plans", [WAREHOUSE,
        field("channel", "运输渠道", required=True), field("destination", "目的地", required=True),
        field("shipment_id", "已有货件号"), field("etd", "预计发货日期", "date"),
        field("eta", "预计到达日期", "date"), field("source_recommendation_no", "来源建议编号")],
        sources=("shipping-plans",), lines=SKU_LINES, shared=False, effect="生成发货计划并提交ERP审批，不实际发货"),
    "QUALITY_INSPECTION": definition("质检结果", "supplier-deliveries", [REASON],
        sources=("supplier-deliveries",), lines=QC_LINES, mode="inspect", effect="对关联送货单提交真实质检结果"),
    "SUPPLIER_RECEIPT": definition("扫码收货", "supplier-deliveries", [REASON, field("receipt_no", "签收凭证编号", required=True)],
        sources=("supplier-deliveries",), lines=SKU_LINES, mode="receive", effect="确认整张送货单收货并生成待入库单，不过账库存"),
    "OUTBOUND_CONFIRM": definition("扫描出库确认", "outbound-orders", [REASON],
        sources=("outbound-orders",), lines=SKU_LINES, mode="confirm", effect="确认原出库单并扣减库存"),
    "TRANSFER_RECEIVE": definition("调拨到仓接收", "outbound-orders", [REASON],
        sources=("outbound-orders",), lines=SKU_LINES, mode="receive-transfer", effect="整单接收已发出调拨并增加目的仓库存"),
    "STOCK_COUNT": definition("库存盘点单", "stock-counts", [field("warehouse_id", "仓库编号", "positive", True), REASON],
        sources=(), lines=COUNT_LINES, effect="生成盘点单并提交ERP审核，不调整库存"),
    "STOCK_ADJUSTMENT": definition("盘点差异调整", "stock-counts", [REASON], sources=("stock-counts",),
        mode="post", effect="对ERP已批准盘点单过账，按已审核差异调整库存"),
    "LOGISTICS_UPDATE": definition("物流跟踪资料", "shipments", [field("carrier", "承运商", required=True),
        field("tracking_no", "运单号", required=True), field("logistics_channel", "物流渠道"),
        field("box_count", "箱数", "positive"), field("total_weight", "总重量（kg）", "decimal"),
        field("total_volume", "总体积（m³）", "decimal"), field("expected_ship_date", "预计发货日期", "date"),
        field("expected_arrival_date", "预计到达日期", "date")], sources=("shipments",), shared=False,
        mode="update", effect="更新已关联货件资料，不伪造发货或签收状态"),
    "LOGISTICS_COST": definition("物流费用登记", "finance", [field("bill_no", "费用凭证编号", required=True), field("counterparty", "往来方", required=True),
        field("currency", "币种", "currency", True), field("amount", "实际费用", "decimal", True),
        field("occurred_at", "发生日期", "date", True), REASON], sources=("shipments",), shared=False,
        effect="登记头程运费凭证，不执行付款"),
    "WAREHOUSE_CREATE": definition("新增仓库", "warehouses", [field("warehouse_code", "仓库编码", required=True),
        field("name", "仓库名称", required=True), field("warehouse_type", "仓库类型", required=True),
        field("country", "国家", required=True), field("manager", "负责人", required=True), REASON]),
    "WAREHOUSE_UPDATE": definition("修改仓库资料", "warehouses", [field("warehouse_code", "仓库编码", required=True),
        field("name", "仓库名称", required=True), field("warehouse_type", "仓库类型", required=True),
        field("country", "国家", required=True), field("manager", "负责人", required=True), REASON],
        sources=("warehouses",), mode="update", effect="修改关联仓库资料，不直接改库存"),
}

ALIASES = {
    "库存明细": {"kind": "query", "resource": "inventory"},
    "库存批次": {"kind": "alias", "target": "库存明细"},
    "质检单": {"kind": "alias", "target": "QUALITY_INSPECTION"},
    "头程物流单": {"kind": "alias", "target": "SHIPPING_PLAN"},
    "物流时效": {"kind": "query", "target": "LOGISTICS_UPDATE", "notice": "缺少真实节点时，实际时效未知"},
    "物流渠道": {"kind": "readonly", "resource": "logistics-directory", "notice": "ERP尚未开放独立维护接口"},
    "承运商管理": {"kind": "readonly", "resource": "logistics-directory", "notice": "ERP尚未开放独立维护接口"},
    "运费试算": {"kind": "calculator", "resource": "freight-quote"},
}


def get_definition(kind):
    if kind not in CATALOG:
        raise HubError("FORM_TYPE_DENIED", 400)
    return CATALOG[kind]


def clean_scalar(value, descriptor):
    if value is None or value == "":
        return None
    kind = descriptor["kind"]
    if kind in {"integer", "positive"}:
        return integer(value)
    if kind == "decimal":
        return number(value)
    if not isinstance(value, str) or len(value) > 500:
        return None
    value = value.strip()
    if not value:
        return None
    if kind == "date":
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            return None
    if kind == "currency":
        from commerce_hub.modules.integrations.adapters.erp_normalization import currency
        return currency(value)
    return value


def normalize_values(kind, values):
    d = get_definition(kind)
    permitted = {f["key"] for f in d["fields"]} | ({"item_list"} if d["lineFields"] else set())
    if not isinstance(values, dict) or set(values) - permitted:
        raise HubError("FORM_FIELD_DENIED", 400)
    result, issues = {}, []
    for f in d["fields"]:
        raw = values.get(f["key"])
        result[f["key"]] = clean_scalar(raw, f)
        if raw not in (None, "") and result[f["key"]] is None:
            issues.append({"field": f["key"], "label": f["label"], "reason": "格式无效，已保留为未知，请人工补齐"})
    if d["lineFields"]:
        lines = values.get("item_list")
        if lines is None:
            lines = []
        if not isinstance(lines, list) or len(lines) > (3000 if kind == "STOCK_COUNT" else 200):
            raise HubError("FORM_LINES_INVALID", 400)
        result["item_list"] = []
        for i, line in enumerate(lines):
            if not isinstance(line, dict) or set(line) - {f["key"] for f in d["lineFields"]}:
                raise HubError("FORM_FIELD_DENIED", 400)
            row = {}
            for f in d["lineFields"]:
                raw = line.get(f["key"])
                row[f["key"]] = clean_scalar(raw, f)
                if raw not in (None, "") and row[f["key"]] is None:
                    issues.append({"field": f"item_list.{i}.{f['key']}", "label": f"第{i+1}行{f['label']}", "reason": "格式无效，请人工补齐"})
            result["item_list"].append(row)
    return result, issues


def validate_values(kind, values):
    d = get_definition(kind)
    issues = []
    for f in d["fields"]:
        if f["required"] and values.get(f["key"]) is None:
            issues.append({"field": f["key"], "label": f["label"], "reason": "未知，请人工补齐"})
        if f["kind"] == "positive" and values.get(f["key"]) is not None and values[f["key"]] <= 0:
            issues.append({"field": f["key"], "label": f["label"], "reason": "已填写为零；此业务要求大于零，请核对"})
    if d["lineFields"]:
        lines = values.get("item_list") or []
        if not lines:
            issues.append({"field": "item_list", "label": "业务明细", "reason": "请填写至少一行真实业务明细"})
        seen = set()
        for i, line in enumerate(lines):
            for f in d["lineFields"]:
                if f["required"] and line.get(f["key"]) is None:
                    issues.append({"field": f"item_list.{i}.{f['key']}", "label": f"第{i+1}行{f['label']}", "reason": "未知，请人工补齐"})
                if f["kind"] == "positive" and line.get(f["key"]) is not None and line[f["key"]] <= 0:
                    issues.append({"field": f"item_list.{i}.{f['key']}", "label": f"第{i+1}行{f['label']}", "reason": "已填写为零；此业务要求大于零，请核对"})
            identity = line.get("sku", line.get("inventory_id"))
            if identity is not None and identity in seen:
                issues.append({"field": "item_list", "label": "业务明细", "reason": "相同商品货号或批次请核对后合并，不能重复提交"})
            seen.add(identity)
    if kind == "TRANSFER_ORDER" and values.get("warehouse_name") == values.get("to_warehouse_name"):
        issues.append({"field": "to_warehouse_name", "label": "调入仓库", "reason": "调入仓和调出仓不能相同"})
    for start, end in (("etd", "eta"), ("expected_ship_date", "expected_arrival_date")):
        if values.get(start) and values.get(end) and values[start] > values[end]:
            issues.append({"field": end, "label": "预计到达日期", "reason": "不能早于预计发货日期"})
    if kind == "LOGISTICS_COST" and values.get("amount") is not None and Decimal(values["amount"]) <= 0:
        issues.append({"field": "amount", "label": "实际费用", "reason": "登记金额必须大于零"})
    if kind in {"STOCK_COUNT", "STOCK_ADJUSTMENT"} and values.get("reason") and len(values["reason"]) < 3:
        issues.append({"field": "reason", "label": "业务原因", "reason": "请填写至少三个字的业务原因"})
    return issues
