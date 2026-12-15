"""Exact owner-ERP field projections; no generated facts at acquisition time."""
from decimal import Decimal
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from .business import resource, quantity
from .operations import project_orders, source_time


def package_id(order, outbound, reference, sku):
    return "shipment-batch:" + digest({"order": order, "outbound": outbound,
                                      "reference": reference, "sku": sku})[:32]


async def collect_workspace_fields(client, profile, p, orders, purchases, existing):
    tenant, sid = profile["sourceTenantId"], p["erpStoreId"]
    zone = profile.get("businessTimezone", "")
    order_index = {r["id"]: r for r in orders}
    projected = {r["id"]: project_orders([r], p, tenant, zone) for r in orders}

    def parent(order_id, sku):
        found = [r for r in projected.get(order_id, []) if r["sku"] == sku]
        return found[0] if len(found) == 1 else None

    async def read(endpoint, query=None):
        try:
            rows, complete = await client.bounded_rows(endpoint, query or {})
            return rows, complete, getattr(client, "last_read_reason", None)
        except HubError as exc:
            return [], False, exc.code

    groups = {}
    purchase_index = {r["id"]: r for r in purchases if r.get("tenant_id") == tenant}
    raw, complete, error = await read("transport-events", {"store_id": sid})
    rows, losses = [], 0
    for r in raw:
        po = purchase_index.get(r.get("purchase_id"))
        if r.get("store_id") != sid or not po or not any(i.get("sku") == r.get("sku") for i in po.get("item_list") or []):
            losses += 1
            continue
        rows.append({"id": "transport:"+str(r["id"]),
                     "purchaseId": "purchase:"+po["order_sn"]+":"+r["sku"], "sku": r["sku"],
                     "warehouseId": str(r.get("warehouse_id") or ""), "node": r.get("node"),
                     "occurredAt": source_time(r.get("occurred_at"), zone), "eta": source_time(r.get("eta"), zone)})
    groups["transportEvents"] = resource(rows, complete and not losses, error or ("EXACT_LINK_MISSING" if losses else None), failed=not complete and not raw)

    raw, complete, error = await read("order-allocations", {"store_id": sid})
    rows, losses = [], 0
    for r in raw:
        if r.get("store_id") != sid or r.get("order_id") not in order_index:
            continue
        order = parent(r["order_id"], r.get("sku"))
        if not order or r.get("warehouse_id") is None:
            losses += 1
            continue
        item = {"id": "allocation:"+str(r["id"]), "orderId": order["id"], "sku": r["sku"],
                "warehouseId": str(r["warehouse_id"]), "quantity": quantity(r.get("quantity")),
                "status": str(r.get("status") or "").strip().upper()}
        # A confirmed zero/unallocated balance is a state, not an allocation event.
        # Positive or completed allocations still require a verifiable event timestamp.
        if r.get("allocated_at") or not (item["status"] == "UNALLOCATED" and item["quantity"] == "0"):
            item["occurredAt"] = source_time(r.get("allocated_at"), zone)
        rows.append(item)
    groups["allocations"] = resource(rows, complete and not losses, error or ("EXACT_LINK_MISSING" if losses else None), failed=not complete and not raw)

    raw_out, out_ok, out_error = await read("outbound-orders", {"store_id": sid})
    outbound_index = {r["id"]: r for r in raw_out if r.get("tenant_id") == tenant and r.get("store_id") == sid}
    packages, outbounds, package_lookup, losses = [], [], {}, 0
    for original in orders:
        for batch in original.get("shipments") or []:
            outbound = outbound_index.get(batch.get("outbound_id"))
            for line in batch.get("items") or batch.get("item_list") or []:
                order = parent(original["id"], line.get("sku"))
                evidence = [i for i in (outbound or {}).get("item_list") or [] if i.get("sku") == line.get("sku")]
                if not order or len(evidence) != 1 or quantity(evidence[0].get("quantity")) != quantity(line.get("quantity")):
                    losses += 1
                    continue
                pid = package_id(original["id"], outbound["id"], batch.get("reference"), line["sku"])
                package_lookup[(original["id"], outbound["id"], line["sku"], batch.get("reference"))] = pid
                shipped = outbound.get("status_text") == "已出库"
                packages.append({"id": pid, "orderId": order["id"], "sku": line["sku"],
                    "quantity": quantity(line["quantity"]), "shippedQty": quantity(line["quantity"]) if shipped else None,
                    "status": "SHIPPED" if shipped else "UNKNOWN"})
                outbounds.append({"id": "outbound:"+pid.removeprefix("shipment-batch:"), "sourceId": str(outbound["id"]),
                    "orderId": order["id"], "packageId": pid, "sku": line["sku"],
                    "warehouseId": str(outbound.get("warehouse_id") or outbound.get("warehouse_name") or ""),
                    "quantity": quantity(line["quantity"]), "status": "SHIPPED" if shipped else "UNKNOWN",
                    "occurredAt": source_time(outbound.get("actual_shipped_at") or batch.get("shipped_at"), zone)})
    reason = out_error or ("EXACT_OUTBOUND_LINK_MISSING" if losses else None)
    groups["packages"] = resource(packages, out_ok and not losses, reason, failed=not out_ok and not raw_out)
    groups["outbounds"] = resource(outbounds, out_ok and not losses, reason, failed=not out_ok and not raw_out)

    raw, complete, error = await read("delivery-events", {"store_id": sid})
    rows, losses = [], 0
    for r in raw:
        if r.get("order_id") not in order_index:
            continue
        key = (r["order_id"], r.get("outbound_id"), r.get("sku"), r.get("reference"))
        order, pid = parent(r["order_id"], r.get("sku")), package_lookup.get(key)
        if r.get("store_id") != sid or not order or not pid:
            losses += 1
            continue
        rows.append({"id": "delivery:"+str(r["id"]), "orderId": order["id"], "packageId": pid,
                     "sku": r["sku"], "quantity": quantity(r.get("quantity")),
                     "occurredAt": source_time(r.get("occurred_at"), zone), "status": r.get("status")})
    groups["trackingEvents"] = resource(rows, complete and not losses, error or ("EXACT_PACKAGE_LINK_MISSING" if losses else None), failed=not complete and not raw)

    raw, complete, error = await read("quality-cohorts", {"store_id": sid})
    rows = [{"id": "cohort:"+str(r["id"]), "sku": r.get("sku"),
        "maturedOrders": quantity(r.get("matured_orders")), "qualityComplaints": quantity(r.get("quality_complaints")),
        "periodFrom": source_time(r.get("period_from"), zone), "periodTo": source_time(r.get("period_to"), zone),
        "matureAt": source_time(r.get("mature_at"), zone), "definitionId": r.get("definition_id")}
        for r in raw if r.get("store_id") == sid]
    groups["cohorts"] = resource(rows, complete, error, failed=not complete and not raw)
    return groups
