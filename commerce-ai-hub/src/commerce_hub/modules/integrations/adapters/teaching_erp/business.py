"""Project actual source document identities without inventing business links."""

from decimal import Decimal
import time
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from .operations import _in_shop, source_time, time_for
from commerce_hub.modules.integrations.adapters.erp_normalization import normalize_rows, number


def resource(rows, complete, reason=None, shared=False, failed=False):
    return {
        "status": "UNAVAILABLE" if failed and not rows else "AVAILABLE",
        "coverage": "COMPLETE" if complete else "PARTIAL",
        "reason": reason,
        "scopeLevel": "TENANT_SHARED" if shared else "STORE",
        "sourceSystem": "TEACHING_ERP",
        "records": rows,
    }


def quantity(value):
    return number(value)


def line_value(row, line, key):
    return line.get(key) if len(row.get("item_list") or []) != 1 else line.get(key, row.get(key))


def project_transfers(rows, profile):
    result = []
    for row in normalize_rows("stock/transfers", rows):
        lines = row.get("item_list") or []
        for index, line in enumerate(lines):
            if not isinstance(line, dict) or not line.get("sku"):
                continue
            item = {
                "id": f"transfer:{row['record_id']}:{index}",
                "sku": str(line["sku"]),
                "fromWarehouseId": row.get("warehouse_name"),
                "toWarehouseId": row.get("destination_name"),
                "status": {"received": "RECEIVED", "in_transit": "IN_TRANSIT", "shipped": "IN_TRANSIT"}.get(
                    row.get("state"), "UNKNOWN"
                ),
                "quantity": quantity(line.get("quantity")),
            }
            # A completed receipt is explicit evidence for each complete transfer line.
            if row.get("state") == "received":
                item["receivedQty"] = quantity(line.get("quantity"))
                item["dispatchedQty"] = quantity(line.get("quantity"))
            elif len(lines) == 1:
                item["dispatchedQty"] = quantity(row.get("quantity"))
                transit = quantity(row.get("in_transit_quantity"))
                if item["dispatchedQty"] is not None and transit is not None:
                    diff = Decimal(item["dispatchedQty"]) - Decimal(transit)
                    if diff >= 0:
                        item["receivedQty"] = quantity(diff)
            result.append(item)
    return result


def project_documents(rows, purchases, tenant):
    result = []
    purchases = normalize_rows("purchase-orders", purchases)
    index = {r["id"]: r for r in purchases if r.get("tenant_id") == tenant}
    for row in normalize_rows("commercial-invoices", rows):
        parent = index.get(row.get("source_id")) if row.get("source_resource") == "purchase-orders" else None
        if not parent:
            continue
        for line in parent.get("item_list") or []:
            if line.get("sku"):
                result.append(
                    {
                        "id": f"invoice:{row['id']}:{line['sku']}",
                        "purchaseId": f"purchase:{parent['order_sn']}:{line['sku']}",
                        "documentType": "COMMERCIAL_INVOICE",
                        # ERP confirmed registration is not independent document verification.
                        "status": {"confirmed": "REGISTERED", "draft": "DRAFT", "void": "VOID"}.get(
                            row.get("status"), "UNKNOWN"
                        ),
                    }
                )
    return result


def project_shipping(rows, p, profile, kind, shared=False):
    result = []
    for row in normalize_rows(kind, rows):
        if row.get("tenant_id") != profile["sourceTenantId"] or (
            not shared and not _in_shop(row, p, profile["sourceTenantId"])
        ):
            continue
        lines = row.get("item_list") or [None]
        for index, line in enumerate(lines):
            line = line or {}
            item = {
                "id": f"{kind}:{row['id']}:{index}",
                "sourceId": str(row["id"]),
                "sku": str(line["sku"]) if line.get("sku") else None,
                "warehouseId": row.get("warehouse_name"),
                "destinationId": row.get("destination"),
                "shipmentId": row.get("shipment_id"),
                "planId": row.get("plan_no"),
                "purchaseId": f"purchase:{row['purchase_order_sn']}:{line['sku']}"
                if row.get("purchase_order_sn") and line.get("sku")
                else None,
                "status": str(row.get("status_text") or "UNKNOWN"),
                "approvalStatus": row.get("approval_status"),
                "quantity": quantity(
                    line_value(row, line, "quantity")
                    if kind != "supplierDeliveries"
                    else line.get("quantity", row.get("total_qty") if len(lines) == 1 else None)
                ),
                "shippedQty": quantity(line_value(row, line, "shipped_qty")),
                "receivedQty": quantity(line_value(row, line, "received_qty")),
                "eta": time_for(
                    row.get("eta") or row.get("expected_arrival_date"),
                    profile,
                    row.get("destination"),
                    "warehouse",
                ),
                "shippedAt": time_for(row.get("shipped_at"), profile, row.get("warehouse_name"), "warehouse"),
                "receivedAt": time_for(row.get("received_at"), profile, row.get("destination"), "warehouse"),
                "updatedAt": source_time(row.get("updated_at"), profile.get("businessTimezone", "")),
            }
            result.append(item)
    return result


def project_returns(rows, orders, p, profile):
    """Only exact order/SKU links enter a shop. Actual refund comes from refund_view."""
    from .operations import project_orders

    order_index = {r["id"]: r for r in normalize_rows("sales-orders", orders)
                   if _in_shop(r, p, profile["sourceTenantId"])}
    returned, refunds, loss = [], [], 0
    for row in normalize_rows("sales-returns", rows):
        parent = order_index.get(row.get("order_id"))
        if not parent:
            continue
        normalized = project_orders([parent], p, profile["sourceTenantId"])
        lines = row.get("item_list") or []
        for index, line in enumerate(lines):
            matches = [r for r in normalized if r.get("sku") == line.get("sku")]
            if len(matches) != 1:
                loss += 1
                continue
            rid = f"return:{row['id']}:{index}"
            item = {
                "id": rid,
                "orderId": matches[0]["id"],
                "sku": line["sku"],
                "requestedQty": quantity(line.get("quantity")),
                "currency": row.get("currency"),
                "status": {
                    "draft": "REQUESTED",
                    "authorized": "AUTHORIZED",
                    "received": "RECEIVED",
                    "refunded": "COMPLETED",
                    "cancelled": "CANCELLED",
                }.get(row.get("state"), "UNKNOWN"),
            }
            quality = [r for r in row.get("quality_list") or [] if r.get("sku") == line.get("sku")]
            if len(quality) == 1:
                good, bad = quantity(quality[0].get("good_qty")), quantity(quality[0].get("bad_qty"))
                if good is not None and bad is not None:
                    item["receivedQty"] = quantity(Decimal(good) + Decimal(bad))
            view = row.get("refund_view") or {}
            authorized = view.get("authorized") or {}
            if len(lines) == 1 and authorized.get("currency") == row.get("currency"):
                item["authorizedAmount"] = quantity(authorized.get("amount"))
            returned.append(item)
            actual = view.get("actual") or {}
            if (
                len(lines) == 1
                and view.get("evidence_status") == "matched"
                and row.get("finance_id") is not None
                and actual.get("currency") == row.get("currency")
                and quantity(actual.get("amount")) is not None
            ):
                refunds.append(
                    {
                        "id": f"refund:{row['finance_id']}",
                        "returnId": rid,
                        "orderId": item["orderId"],
                        "amount": quantity(actual["amount"]),
                        "currency": actual["currency"],
                        "status": "SUCCEEDED",
                        "refundedAt": source_time(
                            row.get("refunded_at"), profile.get("businessTimezone", "")
                        ),
                    }
                )
            elif row.get("state") == "refunded":
                loss += 1
    return returned, refunds, loss


async def collect_business(client, profile, p, orders, purchases, shared):
    """Connect sources used by supply/aftersales, preserving unproved allocation gaps."""
    groups = {}

    async def read(endpoint, query=None):
        try:
            raw, complete = await client.bounded_rows(endpoint, query or {})
            return normalize_rows(endpoint, raw), complete, getattr(client, "last_read_reason", None)
        except HubError as exc:
            return [], False, exc.code

    shipping_keys = set()
    for endpoint, name, shared_resource in (
        ("shipping-plans", "shippingPlans", False),
        ("fba-delivery-orders", "fbaDeliveries", False),
        ("shipments", "shipments", True),
        ("supplier-deliveries", "supplierDeliveries", True),
    ):
        if name == "supplierDeliveries" and not shared:
            continue
        raw, complete, error = await read(endpoint)
        if name == "shipments":
            # Exact keys from authorized store plans/deliveries prove shipment scope.
            raw = [
                r
                for r in raw
                if r.get("tenant_id") == profile["sourceTenantId"] and r.get("shipment_id") in shipping_keys
            ]
        elif not shared_resource:
            raw = [r for r in raw if _in_shop(r, p, profile["sourceTenantId"])]
            shipping_keys.update(r["shipment_id"] for r in raw if r.get("shipment_id"))
        rows = project_shipping(raw, p, profile, name, shared_resource)
        is_shared = name == "supplierDeliveries" and shared
        reason = "TENANT_SHARED_SUPPLY_NOT_STORE_ALLOCATED" if is_shared else None
        if error or not complete:
            reason = (reason + "; " if reason else "") + (error or "SOURCE_PAGE_LIMIT")
        groups[name] = resource(
            rows, complete and not is_shared, reason, is_shared, failed=not complete and not raw
        )
    if shared:
        raw, complete, error = await read("stock/transfers")
        groups["transfers"] = resource(
            project_transfers(raw, profile),
            False,
            "TENANT_SHARED_SUPPLY_NOT_STORE_ALLOCATED"
            + ("; " + (error or "SOURCE_PAGE_LIMIT") if not complete else ""),
            True,
            failed=not complete and not raw,
        )
        invoices, complete, error = await read("commercial-invoices")
        docs = project_documents(invoices, purchases, profile["sourceTenantId"])
        reason = "ERP_INVOICE_REGISTRATION_ONLY; TENANT_SHARED_SUPPLY_NOT_STORE_ALLOCATED" + (
            "; " + (error or "SOURCE_PAGE_LIMIT") if not complete else ""
        )
        groups["documents"] = resource(docs, False, reason, True, failed=not complete and not invoices)
        groups["invoices"] = resource(docs, False, reason, True, failed=not complete and not invoices)

    from commerce_hub.modules.integrations.erp_connection import own_erp
    owner = own_erp(getattr(client, "settings", None))
    return_rows, complete = [], True
    candidates = []
    if owner:
        # Owner ERP stores the scope on each return, so all pages can be enumerated directly.
        return_rows, complete, _ = await read("sales-returns", {"store_id": p["erpStoreId"]})
        known = {r["id"] for r in orders}
        for oid in sorted({r.get("order_id") for r in return_rows} - known):
            if oid is None:
                complete = False
                continue
            parent, ok, _ = await read("sales-orders", {"ids": str(oid)})
            orders.extend(r for r in parent if r.get("id") == oid and _in_shop(r, p, profile["sourceTenantId"]))
            complete &= ok and len(parent) == 1
    else:
        candidates = sorted(orders, key=lambda r: (
            str(r.get("refund_status") or "").strip().casefold() in {"", "none", "no_refund", "未退款", "无退款", "无", "not_refunded"},
            -int(r["id"])))
        for order in candidates[:200]:
            if getattr(client, "calls", 0) >= getattr(client, "max_calls", 500) - 50:
                complete = False
                break
            raw, ok, _ = await read("sales-returns", {"order_id": order["id"]})
            complete &= ok
            return_rows.extend(r for r in raw if r.get("order_id") == order["id"])
    returned, refunds, loss = project_returns(return_rows, orders, p, profile)
    # Refund status may omit return-only requests; do not assert complete returns enumeration.
    reason = (
        "BOUNDED_ORIGINAL_ORDER_RETURNS; REFUND_STATUS_PRIORITY"
        + ("; SOURCE_PAGE_LIMIT" if not complete or len(candidates) > 200 else "")
        + ("; UNLINKED_RETURN_OR_REFUND_EVIDENCE" if loss else "")
    )
    exact = owner and complete and not loss
    groups["returns"] = resource(returned, exact, None if exact else reason)
    groups["refunds"] = resource(refunds, exact, None if exact else reason)
    if not owner:
        groups.update(await collect_fulfillment(client, profile, p, orders))
    return groups


async def collect_fulfillment(client, profile, p, orders):
    """Read only exact workflow outbound IDs; legacy orders keep explicit gaps."""
    if not hasattr(client, "_get"):
        return {}
    packages, outbounds, losses = [], [], 0
    for order in orders[:20]:
        if (
            getattr(client, "calls", 0) >= getattr(client, "max_calls", 500) - 10
            or time.monotonic() - getattr(client, "started", time.monotonic())
            >= getattr(client, "max_seconds", 240) - 30
        ):
            break
        try:
            workflow = await client._get("/api/v1/sales-workflow/" + str(order["id"]), coded=True)
            if workflow.get("order_id") != order["id"]:
                losses += 1
                continue
            from .operations import project_orders

            normalized = project_orders([order], p, profile["sourceTenantId"])
            for batch in workflow.get("shipments") or []:
                if batch.get("order_id") != order["id"] or type(batch.get("outbound_id")) is not int:
                    losses += 1
                    continue
                raw = await client._get("/api/v1/outbound-orders/" + str(batch["outbound_id"]))
                if raw.get("id") != batch["outbound_id"] or raw.get("tenant_id") != profile["sourceTenantId"]:
                    losses += 1
                    continue
                for line in batch.get("item_list") or []:
                    parents = [r for r in normalized if r.get("sku") == line.get("sku")]
                    evidence = [r for r in raw.get("item_list") or [] if r.get("sku") == line.get("sku")]
                    if (
                        len(parents) != 1
                        or len(evidence) != 1
                        or quantity(line.get("quantity")) != quantity(evidence[0].get("quantity"))
                        or quantity(line.get("quantity")) is None
                    ):
                        losses += 1
                        continue
                    token = digest(
                        {
                            "order": order["id"],
                            "outbound": raw["id"],
                            "reference": batch.get("reference"),
                            "sku": line["sku"],
                        }
                    )[:32]
                    pid = "shipment-batch:" + token
                    shipped = raw.get("status_text") == "已出库"
                    packages.append(
                        {
                            "id": pid,
                            "orderId": parents[0]["id"],
                            "sku": line["sku"],
                            "quantity": quantity(line["quantity"]),
                            "shippedQty": quantity(line["quantity"]) if shipped else None,
                            "status": "SHIPPED" if shipped else "UNKNOWN",
                        }
                    )
                    outbounds.append(
                        {
                            "id": "outbound:" + token,
                            "sourceId": str(raw["id"]),
                            "orderId": parents[0]["id"],
                            "packageId": pid,
                            "sku": line["sku"],
                            "warehouseId": raw.get("warehouse_name"),
                            "quantity": quantity(evidence[0]["quantity"]),
                            "occurredAt": time_for(
                                raw.get("create_time"), profile, raw.get("warehouse_name"), "warehouse"
                            ),
                            "status": "SHIPPED" if shipped else "UNKNOWN",
                        }
                    )
        except HubError:
            losses += 1
    reason = "BOUNDED_SALES_WORKFLOW; LEGACY_OR_UNMANAGED_ORDERS_HAVE_NO_EXACT_SHIPMENT_CHAIN"
    if losses:
        reason += "; UNLINKED_OR_CONFLICTING_WORKFLOW=" + str(losses)
    return {"packages": resource(packages, False, reason), "outbounds": resource(outbounds, False, reason)}
