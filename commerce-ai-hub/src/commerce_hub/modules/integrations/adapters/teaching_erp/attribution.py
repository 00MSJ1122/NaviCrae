"""Resolve supply to exact authorized SKU/store/warehouse keys; never split header totals."""

from commerce_hub.foundation.clock import digest
from commerce_hub.modules.integrations.adapters.erp_normalization import normalize_rows, number
from .inventory import resolve_store
from .operations import source_time


def quantity(value):
    return number(value)


def project_arrivals(purchases, transfers, profile, shops, warehouses, store_id, complete):
    selected = next(p for p in profile["stores"] if p["localStoreId"] == store_id)
    tenant = profile["sourceTenantId"]
    records, unresolved = [], []
    names = {}
    for wid, row in warehouses.items():
        names.setdefault(row["name"], []).append(str(wid))
    for resource, rows in (("purchase-orders", purchases), ("stock/transfers", transfers)):
        for row in normalize_rows(resource, rows):
            if row.get("tenant_id") != tenant:
                continue
            status = row.get("status_text") if resource == "purchase-orders" else row.get("state")
            active = status in ({"待下单", "待到货"} if resource == "purchase-orders" else {"in_transit", "shipped"})
            if not active:
                continue
            attribution = resolve_store(row, selected, tenant, shops)
            # Explicit other-store evidence must never become a pending task in this store.
            if attribution == "OTHER":
                continue
            lines = row.get("item_list") or ([row] if row.get("sku") else [{}])
            warehouse_name = row.get("warehouse_name") if resource == "purchase-orders" else row.get("destination_name")
            candidates = names.get(warehouse_name, [])
            for index, line in enumerate(lines):
                sku = line.get("sku")
                key = "pending_qty" if resource == "purchase-orders" else "in_transit_quantity"
                raw = line.get(key) if len(lines) > 1 else line.get(key, row.get(key))
                amount = quantity(raw)
                eta = source_time(row.get("planned_arrival") or row.get("expected_arrival_date"),
                                  profile.get("localTimezones", {}).get(warehouse_name, ""))
                reasons = []
                if attribution != "MATCH":
                    reasons.append("店铺归属未知，保留共享供应，须人工核对")
                if len(candidates) != 1:
                    reasons.append("目的仓库无法唯一对应ERP仓库")
                if not sku:
                    reasons.append("SKU缺失")
                if amount is None:
                    reasons.append("逐SKU在途数量未知")
                if eta is None:
                    reasons.append("预计到货时间或时区未知")
                identity = f"{resource}:{row.get('id', row.get('record_id'))}:{index}"
                if reasons:
                    unresolved.append({"id": digest([store_id if attribution == "MATCH" else "TENANT_SHARED", identity]), "sourceType": resource,
                                       "sourceId": identity, "sku": sku, "storeId": store_id if attribution == "MATCH" else "TENANT_SHARED",
                                       "warehouseId": candidates[0] if len(candidates) == 1 else None,
                                       "warehouseName": warehouse_name,
                                       "reason": "；".join(reasons), "status": "PENDING",
                                       "sourceHash": digest([sku, amount, raw, warehouse_name, eta, attribution, status])})
                else:
                    records.append({"id": identity, "sku": str(sku), "storeId": store_id,
                                    "warehouseId": candidates[0], "quantity": amount,
                                    "eta": eta, "status": "CONFIRMED", "sourceType": resource})
    return records, unresolved, complete and not unresolved
