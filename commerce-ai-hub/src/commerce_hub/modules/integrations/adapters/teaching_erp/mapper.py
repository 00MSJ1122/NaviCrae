from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.erp_normalization import normalize_row, number, timestamp

ORDER = "id tenant_id order_sn platform_order_sn platform store_name site country fulfillment_status payment_status refund_status created_at updated_at".split()
PRODUCT = "id tenant_id sku name model category product_type material brand description hs_code customs_name origin_country qc_method qc_standard updated_at".split()
RETURN = "id return_no order_id state authorized_at received_at refunded_at local_only".split()


def safe(row, fields, source_timezone):
    out = {k: row[k] for k in fields if k in row}
    for k in list(out):
        if k.endswith("_at"):
            out[k] = timestamp(out[k], source_timezone)
        elif not (out[k] is None or type(out[k]) in {str, int, bool, float}):
            raise HubError("ERP_FIELD_INVALID", 409)
    return out


def items(row):
    rows = row.get("item_list", [])
    if not isinstance(rows, list) or len(rows) > 100:
        raise HubError("ERP_ITEMS_LIMIT", 409)
    result = []
    for x in rows:
        amount = number(x.get("quantity")) if isinstance(x, dict) else None
        if (
            not isinstance(x, dict)
            or not isinstance(x.get("sku"), str)
            or not x["sku"].strip()
            or amount is None
            or amount == "0"
        ):
            raise HubError("ERP_FIELD_INVALID", 409)
        result.append({"sku": x["sku"].strip(), "quantity": amount})
    return result


def project_bundle(order, products, returns, p, order_sn, source_timezone=""):
    order = normalize_row("sales-orders", order)
    products = [normalize_row("products", row) for row in products]
    returns = [normalize_row("sales-returns", row) for row in returns]
    if order.get("order_sn") != order_sn:
        raise HubError("ERP_EXACT_MATCH_FAILED", 409)
    if order.get("tenant_id") != p["erpTenantId"] or any(
        order.get(k) != p[k] for k in ("platform", "store_name", "site")
    ):
        raise HubError("ERP_MAPPING_DENIED", 403)
    o = safe(order, ORDER, source_timezone)
    o["item_list"] = items(order)
    wanted = {i["sku"] for i in o["item_list"]}
    ps = []
    for product in products:
        if product.get("tenant_id") != p["erpTenantId"] or product.get("sku") not in wanted:
            raise HubError("ERP_PRODUCT_IDENTITY_MISMATCH", 403)
        ps.append(safe(product, PRODUCT, source_timezone))
    rs = []
    for r in returns:
        if r.get("order_id") != order.get("id"):
            raise HubError("ERP_RETURN_ORDER_MISMATCH", 409)
        v = safe(r, RETURN, source_timezone)
        v["item_list"] = items(r)
        rs.append(v)
    return {
        "kind": "ERP_ORDER_BUNDLE",
        "orderId": order_sn,
        "storeId": p["localStoreId"],
        "deliveredAt": None,
        "customerItemCondition": "UNKNOWN",
        "requiredFieldsMissing": ["deliveredAt", "customerItemCondition", "approvedPolicy"],
        "order": o,
        "products": sorted(ps, key=lambda r: r["sku"]),
        "returns": sorted(rs, key=lambda r: r["id"]),
    }
