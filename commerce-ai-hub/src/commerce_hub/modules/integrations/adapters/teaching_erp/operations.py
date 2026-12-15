from commerce_hub.modules.integrations.erp_connection import approved_profile, check_profile_connection, erp_system, dataset_kind
"""Explicit user-approved store restriction for bounded, de-identified teaching ERP reads."""

import hashlib
import json
from datetime import date, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from commerce_hub.foundation.clock import iso, utcnow, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.contracts.operations import RESOURCE_NAMES, validate_bundle
from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient
from commerce_hub.modules.integrations.adapters.erp_normalization import normalize_rows, number, timestamp


class OperationsClient(ErpClient):
    max_calls = 500
    max_seconds = 240
    request_seconds = 15
    read_resources = ErpClient.read_resources | {
        "inventory",
        "customer-voice",
        "customer-tickets",
        "purchase-orders",
        "inbound-orders",
        "supplier-deliveries",
        "shipping-plans",
        "shipments",
        "fba-delivery-orders",
        "outbound-orders",
        "stock/transfers",
        "stock/balances",
        "commercial-invoices",
        "warehouses",
        "sales-workflow",
        "transport-events", "order-allocations", "delivery-events", "quality-cohorts",
    }

    detail_resources = ErpClient.detail_resources | {"sales-workflow", "outbound-orders"}

    async def bounded_rows(self, resource, params=None):
        if resource not in self.read_resources:
            raise HubError("ERP_ENDPOINT_DENIED", 409)
        query = dict(params or {})
        if set(query) - {
            "date_from",
            "date_to",
            "store_id",
            "kind",
            "order_id",
            "match",
            "store_name",
            "platform",
            "site",
            "source_resource",
            "source_id",
            "ids",
            "shipment_id",
        }:
            raise HubError("ERP_QUERY_DENIED", 409)
        from .pagination import read_pages

        rows, complete, reason = await read_pages(self, resource, query)
        self.last_read_reason = reason
        return rows, complete


def authorize_profile(profile, wire, me, shops, store_id):
    check_profile_connection(profile, me)
    shops = normalize_rows("store-authorizations", shops)
    if (
        not approved_profile(profile)
        or profile.get("actorId") != wire["actorId"]
        or profile.get("tenantId") != wire["tenantId"]
        or profile.get("environment") != wire["environment"]
        or store_id not in wire["storeIds"]
        or me.get("id") != profile.get("sourceActorId")
    ):
        raise HubError("OPERATIONS_MAPPING_DENIED", 403)
    matches = [x for x in profile.get("stores", []) if x["localStoreId"] == store_id]
    if len(matches) != 1:
        raise HubError("OPERATIONS_MAPPING_DENIED", 403)
    p = matches[0]
    source = [x for x in shops if x.get("id") == p["erpStoreId"]]
    if (
        len(source) != 1
        or source[0].get("tenant_id") != profile.get("sourceTenantId")
        or any(source[0].get(k) != p[k] for k in ("platform", "store_name", "site"))
    ):
        raise HubError("OPERATIONS_MAPPING_DENIED", 403)
    if "scope" in me and me["scope"] is not None:
        scope = me["scope"]
        if (
            not isinstance(scope, dict)
            or not isinstance(scope.get("shops"), list)
            or p["erpStoreId"] not in scope["shops"]
        ):
            raise HubError("ERP_SCOPE_UNKNOWN", 403)
    elif me.get("role") != "administrator" or me.get("permissions") != ["*"]:
        raise HubError("ERP_SCOPE_UNKNOWN", 403)
    # Administrator visibility is restricted locally to the exact user-approved identities above.
    return p


def authorize_shared_supply(profile, wire, me, shops, contributors):
    expected = {x["localStoreId"] for x in profile.get("stores", [])}
    if not contributors or set(contributors) != expected or not shared_supply_allowed(profile, wire, shops):
        raise HubError("OPERATIONS_SHARED_SCOPE_DENIED", 403)
    if explicit_shared_supply(profile):
        if me.get("role") != "administrator" or me.get("permissions") != ["*"] or me.get("scope") is not None:
            raise HubError("OPERATIONS_SHARED_SCOPE_DENIED", 403)
    for store in contributors:
        authorize_profile(profile, wire, me, shops, store)


def normalization_losses(name, raw, projected, p, tenant):
    if name == "orders":
        return sum(
            1
            for row in raw
            if _in_shop(row, p, tenant)
            and (
                not row.get("item_list")
                or any(not isinstance(line, dict) or not line.get("sku") for line in row.get("item_list", []))
            )
        )
    if name == "inventory":
        return sum(
            1
            for row in raw
            if row.get("tenant_id") == tenant
            and row.get("store_id") == p["erpStoreId"]
            and (not row.get("sku") or row.get("wid") is None)
        )
    return 0


def _in_shop(row, p, tenant):
    if row.get("tenant_id") != tenant:
        return False
    if row.get("store_id") is not None:
        return row["store_id"] == p["erpStoreId"] and (
            not row.get("store_name") or row["store_name"] == p["store_name"]
        )
    return row.get("store_name") == p["store_name"] and (
        not row.get("platform") or row["platform"] == p.get("platform")
    )


def normalization_report(client, profile, p, *, shared=False, catalog_skus=()):
    """Source errors obey the same store boundary as the published facts."""
    if not hasattr(client, "normalization"):
        return None

    def include(resource, row):
        if resource == "store-authorizations":
            return row.get("tenant_id") == profile["sourceTenantId"] and row.get("id") == p["erpStoreId"]
        if resource == "customer-voice":
            return row.get("store_id") == p["erpStoreId"]
        if row.get("tenant_id") != profile["sourceTenantId"]:
            return False
        if resource == "products":
            return catalog_skus is None or row.get("sku") in catalog_skus
        if resource == "warehouses":
            return True
        if shared and resource in {"purchase-orders", "inbound-orders", "stock/transfers", "supplier-deliveries", "commercial-invoices"}:
            return True
        return _in_shop(row, p, profile["sourceTenantId"])

    return client.normalization.report(include)


def project_orders(rows, p, tenant, source_timezone=""):
    result = []
    for row in normalize_rows("sales-orders", rows):
        if not _in_shop(row, p, tenant):
            continue
        for i, line in enumerate(row.get("item_list") or []):
            if not isinstance(line, dict) or not line.get("sku"):
                continue
            item = {
                "id": f"order:{row['id']}:{line['sku']}:{i}",
                "sku": str(line["sku"]),
                "status": {
                    "fulfilled": "SHIPPED",
                    "unfulfilled": "OPEN",
                    "partial": "OPEN",
                    "partially_fulfilled": "OPEN",
                    "cancelled": "CANCELLED",
                    "canceled": "CANCELLED",
                }.get(
                    row.get("fulfillment_status"),
                    {"待发货": "OPEN", "已取消": "CANCELLED", "已发货": "SHIPPED"}.get(
                        row.get("status_text"), "UNKNOWN"
                    ),
                ),
            }
            if row.get("status_text") in {"已取消", "已作废"}:
                item["status"] = "CANCELLED"
            if line.get("quantity") is not None:
                item["quantity"] = number(line["quantity"])
            if row.get("currency"):
                item["currency"] = row["currency"]
            for source, target in (("promised_ship_at", "promisedShipAt"), ("promised_delivery_at", "promisedDeliveryAt")):
                if row.get(source):
                    item[target] = source_time(row[source], source_timezone)
            allocated = line.get("allocated_qty", row.get("allocated_qty") if len(row.get("item_list") or []) == 1 else None)
            if allocated is not None:
                item["allocatedQty"] = number(allocated)
            # Promises and allocations are consumed only when explicitly maintained by ERP.
            result.append(item)
    return result


def project_inventory(rows, store_id, tenant, asof):
    result = []
    for row in normalize_rows("inventory", rows):
        if (
            row.get("tenant_id") != tenant
            or row.get("store_id") != store_id
            or not row.get("sku")
            or row.get("wid") is None
        ):
            continue
        item = {
            "id": "inventory:" + str(row["id"]),
            "sku": str(row["sku"]),
            "warehouseId": str(row["wid"]),
            "storeId": str(store_id),
            "batchNo": row.get("batch_no"),
            "system": "ERP",
            "asOf": asof,
            "unit": row.get("unit"),
            "bucketSemantics": row.get('bucket_semantics') if row.get('bucket_semantics') in {'DISJOINT', 'OVERLAPPING'} else 'UNKNOWN',
        }
        for src, dst in (("quantity", "stock"), ("available", "available")):
            if row.get(src) is not None:
                item[dst] = number(row[src])
        for key in ('reserved', 'frozen'):
            if row.get(key) is not None:
                item[key] = number(row[key])
        if row.get('defective') is not None and row.get('unavailable_other') is not None:
            item['unsellable'] = number(Decimal(str(row['defective']))+Decimal(str(row['unavailable_other'])))
        # reserved/frozen/unsellable are not present in this endpoint; never fabricate zero buckets.
        result.append(item)
    return result


def category(text):
    value = str(text).lower()
    if any(x in value for x in ("破损", "质量", "次品", "坏", "damag", "defect", "broken")):
        return "QUALITY", "DEFECT"
    if any(x in value for x in ("物流", "未收", "催", "配送", "late", "deliver", "tracking")):
        return "DELIVERY", "LATE"
    if any(x in value for x in ("退款", "退货", "refund", "return")):
        return "RETURN_REFUND", "OTHER"
    return "OTHER", "OTHER"


def source_time(value, source_timezone=""):
    return timestamp(value, source_timezone)


def project_voices(rows, store_id, observed_at, source_timezone=""):
    result = []
    for row in normalize_rows("customer-voice", rows):
        if row.get("store_id") != store_id:
            continue
        cat, issue = category(str(row.get("title") or "") + " " + str(row.get("body") or ""))
        key = str(row.get("source_record_key") or row["id"])
        result.append(
            {
                "id": "voice:" + str(row["id"]),
                "sourceId": hashlib.sha256(key.encode()).hexdigest()[:24],
                "sku": str(row["sku"]) if row.get("sku") else None,
                "category": cat,
                "issue": issue,
                "occurredAt": source_time(row.get("created_at"), source_timezone),
                "status": "OBSERVED",
            }
        )
    return result


def load_operations_profile():
    from commerce_hub.foundation.paths import ROOT

    try:
        value = json.loads((ROOT / "var/erp-profiles/operations-stores.json").read_text("utf8"))
    except (OSError, ValueError):
        raise HubError("OPERATIONS_MAPPING_REQUIRED", 409) from None
    return value


async def capture_operations(c, scope, store_id, date_from, date_to, client=None, *, publish=True):
    from commerce_hub.foundation.identity import CurrentAccess
    from commerce_hub.modules.integrations.operations import publish_operations

    CurrentAccess(c.db).check(scope.to_wire())
    try:
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (ValueError, TypeError):
        raise HubError("OPERATIONS_WINDOW_INVALID", 400) from None
    today = utcnow().replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).date()
    if start > end or (end - start).days > 31 or end > today:
        raise HubError("OPERATIONS_WINDOW_INVALID", 400)
    profile = load_operations_profile()

    async def collect(client):
        me = await client.me()
        shops = await client.page("store-authorizations")
        p = authorize_profile(profile, scope.to_wire(), me, shops, store_id)
        stamp = iso(utcnow())
        resources = {
            name: {
                "status": "UNAVAILABLE",
                "coverage": "PARTIAL",
                "reason": "SOURCE_NOT_PROVIDED_OR_STORE_LINK_UNVERIFIED",
                "records": [],
            }
            for name in RESOURCE_NAMES
        }
        window = {"date_from": date_from, "date_to": date_to, "match": "exact"}

        async def get(name, endpoint, query, project):
            try:
                raw, complete = await client.bounded_rows(endpoint, query)
                raw = normalize_rows(endpoint, raw)
                records = project(raw)
                losses = normalization_losses(name, raw, records, p, profile["sourceTenantId"])
                complete = complete and not losses
                resources[name] = {
                    "status": "UNAVAILABLE" if not raw and not complete else "AVAILABLE",
                    "coverage": "COMPLETE" if complete else "PARTIAL",
                    "reason": ("NORMALIZATION_IN_SCOPE_ROWS=" + str(losses))
                    if losses
                    else (
                        None
                        if complete
                        else getattr(client, "last_read_reason", None) or "PAGE_LIMIT_OR_SOURCE_CHANGED"
                    ),
                    "records": records,
                    "sourceSystem": "TEACHING_ERP",
                    "observedAt": stamp,
                }
                return raw, complete
            except HubError as e:
                resources[name] = {
                    "status": "UNAVAILABLE",
                    "coverage": "PARTIAL",
                    "reason": e.code,
                    "records": [],
                }
                return [], False

        orders, orders_complete = await get(
            "orders", "sales-orders", window, lambda rows: project_orders(rows, p, profile["sourceTenantId"], profile.get("businessTimezone", ""))
        )
        orders = [x for x in orders if _in_shop(x, p, profile["sourceTenantId"])]
        await get(
            "inventory",
            "inventory",
            {"store_id": str(p["erpStoreId"]), "match": "exact"},
            lambda rows: project_inventory(rows, p["erpStoreId"], profile["sourceTenantId"], stamp),
        )
        voice_rows = []
        voice_complete = True
        voice_successes = 0
        for kind in ("reviews", "feedback"):
            raw, complete = await get(
                "voices",
                "customer-voice",
                {"date_from": date_from, "date_to": date_to, "store_id": p["erpStoreId"], "kind": kind},
                lambda rows: project_voices(
                    rows, p["erpStoreId"], stamp, profile.get("businessTimezone", "")
                ),
            )
            if resources["voices"]["status"] == "AVAILABLE":
                voice_successes += 1
                voice_rows.extend(resources["voices"]["records"])
            voice_complete &= complete
        resources["voices"] = {
            "status": "AVAILABLE" if voice_successes else "UNAVAILABLE",
            "coverage": "COMPLETE" if voice_complete else "PARTIAL",
            "reason": None if voice_complete else "PARTIAL_VOC_CAPTURE",
            "records": voice_rows,
            "sourceSystem": "TEACHING_ERP",
            "observedAt": stamp,
        }

        def tickets(rows):
            result = []
            order_map = {x.get("order_sn"): x for x in orders}
            for x in normalize_rows("customer-tickets", rows):
                if x.get("tenant_id") != profile["sourceTenantId"] or x.get("store_name") != p["store_name"]:
                    continue
                cat, _ = category(x.get("subject") or "")
                item = {
                    "id": "ticket:" + str(x["id"]),
                    "category": cat,
                    "status": {
                        "已关闭": "CLOSED",
                        "已解决": "CLOSED",
                        "待处理": "OPEN",
                        "处理中": "IN_PROGRESS",
                        "待回复": "PENDING",
                        "未处理": "OPEN",
                    }.get(x.get("status_text"), "UNKNOWN"),
                    "occurredAt": source_time(
                        x.get("created_time") or x.get("created_at"), profile.get("businessTimezone", "")
                    ),
                }
                # A header may identify an order but cannot prove a package, promise, or customer receipt.
                if x.get("order_sn") in order_map:
                    order = order_map[x["order_sn"]]
                    lines = project_orders([order], p, profile["sourceTenantId"])
                    if len(lines) == 1:
                        item["orderId"] = lines[0]["id"]
                result.append(item)
            return result

        await get("tickets", "customer-tickets", window, tickets)
        purchases = []
        shared_ids = []
        shared_authorized = shared_supply_allowed(profile, scope.to_wire(), shops)
        if shared_authorized:
            try:
                authorize_shared_supply(
                    profile, scope.to_wire(), me, shops, [x["localStoreId"] for x in profile["stores"]]
                )
            except HubError:
                shared_authorized = False
                for name in ("purchaseOrders", "receipts", "qualityInspections"):
                    resources[name]["reason"] = "SHARED_CONTRIBUTOR_NOT_AUTHORIZED"
        if shared_authorized:
            try:
                purchases, po_complete = await client.bounded_rows("purchase-orders", {})
                po_reason = getattr(client, "last_read_reason", None)
                inbounds, in_complete = await client.bounded_rows("inbound-orders", {})
                in_reason = getattr(client, "last_read_reason", None)
                previous = None
                from sqlalchemy import select
                from commerce_hub.infrastructure.mysql import FactRecord
                from commerce_hub.infrastructure.artifacts import ArtifactRef

                with c.db.uow() as session:
                    prev = session.scalar(
                        select(FactRecord)
                        .where(
                            FactRecord.tenant_id == scope.tenant_id,
                            FactRecord.environment == scope.environment,
                            FactRecord.store_id == store_id,
                            FactRecord.source_system == erp_system(c.settings, "OPERATIONS"),
                        )
                        .order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())
                    )
                    if prev and not prev.revoked:
                        previous = json.loads(c.store.read(ArtifactRef(prev.payload_ref, prev.content_hash)))
                resources.update(project_shared_supply(purchases, inbounds, profile, previous))
                for name, raw, complete, reason in (
                    ("purchaseOrders", purchases, po_complete, po_reason),
                    ("receipts", inbounds, in_complete, in_reason),
                    ("qualityInspections", inbounds, in_complete, in_reason),
                ):
                    if not raw and not complete:
                        resources[name]["status"] = "UNAVAILABLE"
                        resources[name]["reason"] = reason or "SOURCE_PAGE_LIMIT"
                shared_ids = sorted(x["localStoreId"] for x in profile["stores"])
                for name in ("purchaseOrders", "receipts", "qualityInspections"):
                    if not po_complete or not in_complete:
                        resources[name]["reason"] += "; SOURCE_PAGE_LIMIT"
            except HubError as exc:
                resources["purchaseOrders"]["reason"] = exc.code
        from .business import collect_business

        resources.update(await collect_business(client, profile, p, orders, purchases, shared_authorized))
        # Include exact parent orders fetched for current return records, even when ordered earlier.
        resources["orders"]["records"] = project_orders(orders, p, profile["sourceTenantId"], profile.get("businessTimezone", ""))
        from commerce_hub.modules.integrations.erp_connection import own_erp
        if own_erp(c.settings):
            from .workspace_fields import collect_workspace_fields
            resources.update(await collect_workspace_fields(client, profile, p, orders, purchases, resources))
        else:
            resources["trackingEvents"]["reason"] = "NO_CUSTOMER_LAST_MILE_OR_POD_SOURCE"
            resources["cohorts"]["reason"] = "NO_MATURE_ORDER_COMPLAINT_DENOMINATOR"
        for group in resources.values():
            group['sourceSystem'] = erp_system(c.settings)
            for record in group['records']:
                if record.get('sourceSystem') == 'TEACHING_ERP':
                    record['sourceSystem'] = erp_system(c.settings)
            if len(group["records"]) > 5000:
                group["records"] = group["records"][:5000]
                group["coverage"] = "PARTIAL"
                group["reason"] = "NORMALIZED_RECORD_LIMIT"
        finished = iso(utcnow())
        # All reads precede publication; recheck current remote identity at the end.
        final_me = await client.me()
        final_shops = await client.page("store-authorizations")
        authorize_profile(profile, scope.to_wire(), final_me, final_shops, store_id)
        if shared_ids:
            authorize_shared_supply(profile, scope.to_wire(), final_me, final_shops, shared_ids)
        bundle = validate_bundle(
            {
                "schemaVersion": "operations-v1",
                "tenantId": scope.tenant_id,
                "environment": scope.environment,
                "storeId": store_id,
                "sourceMode": "erp-readonly",
                "dataAsOf": stamp,
                "capturedAt": finished,
                "datasetKind": dataset_kind(c.settings),
                "mappingHash": digest(profile),
                "queryWindow": {"fromDate": date_from, "toDate": date_to},
                "sharedStoreIds": shared_ids,
                "sourceLabel": p["store_name"]
                + " / "
                + p["platform"]
                + (" / 自有ERP数据；业务查询窗口 " if profile.get("connectionId") else " / ERP教学数据；业务查询窗口 ")
                + date_from
                + "—"
                + date_to
                + "；库存为采集时观察，非历史原子快照",
                "resources": resources,
                "normalization": normalization_report(client, profile, p, shared=shared_authorized),
            }
        )
        return {
            **(publish_operations(c, scope, bundle) if publish else {"bundle": bundle}),
            "httpCalls": client.calls,
            "businessWrites": 0,
            "normalization": bundle.get("normalization"),
            "coverage": {
                k: {
                    "status": v["status"],
                    "coverage": v["coverage"],
                    "count": len(v["records"]),
                    "reason": v.get("reason"),
                }
                for k, v in resources.items()
            },
        }

    if client is not None:
        return await collect(client)
    async with OperationsClient(c.settings) as remote:
        return await collect(remote)


async def verify_operations_origin(guard, manifest):
    from commerce_hub.foundation.identity import CurrentAccess
    from commerce_hub.infrastructure.artifacts import ArtifactRef

    wire = manifest["scope"]
    CurrentAccess(guard.db).check(wire)
    profile = load_operations_profile()
    ref = manifest["facts"][0]
    fact = json.loads(guard.store.read(ArtifactRef(ref["payloadRef"], ref["contentHash"])))
    if fact.get("mappingHash") != digest(profile):
        raise HubError("SOURCE_CHANGED", 409)
    async with OperationsClient(guard.settings) as client:
        me, shops = await client.me(), await client.page("store-authorizations")
        authorize_profile(profile, wire, me, shops, fact["storeId"])
        if fact.get("sharedStoreIds") or any(
            g.get("scopeLevel") == "TENANT_SHARED" for g in fact["resources"].values()
        ):
            authorize_shared_supply(profile, wire, me, shops, fact.get("sharedStoreIds", []))
    CurrentAccess(guard.db).check(wire)


def time_for(value, profile, warehouse, kind):
    from commerce_hub.modules.integrations.adapters.teaching_erp.mapper import timestamp

    zone = (
        profile.get("businessTimezone", "")
        if kind == "business"
        else profile.get("localTimezones", {}).get(warehouse, "")
    )
    return timestamp(value, zone)


def explicit_shared_supply(profile):
    grant = profile.get("tenantSharedSupply", {})
    return (
        grant.get("approvedBy") == ("USER_2026-11-15" if profile.get("connectionId") else "USER_2026-11-14")
        and grant.get("sourceTenantId") == profile.get("sourceTenantId")
        and set(grant.get("contributorStoreIds", []))
        == {x["localStoreId"] for x in profile.get("stores", [])}
    )


def shared_supply_allowed(profile, wire, shops):
    source = {x["id"] for x in shops if x.get("tenant_id") == profile.get("sourceTenantId")}
    selected = {x["erpStoreId"] for x in profile.get("stores", [])}
    locals_ = {x["localStoreId"] for x in profile.get("stores", [])}
    return (
        bool(source)
        and (source == selected or (explicit_shared_supply(profile) and selected <= source))
        and locals_ <= set(wire["storeIds"])
        and profile.get("tenantId") == wire["tenantId"]
        and profile.get("actorId") == wire["actorId"]
    )


def project_shared_supply(purchases, inbounds, profile, previous=None):
    """Shared procurement is never represented as belonging to an individual shop."""
    reason = "TENANT_SHARED_SUPPLY_NOT_STORE_ALLOCATED"
    groups = {
        name: {
            "status": "AVAILABLE",
            "coverage": "PARTIAL",
            "reason": reason,
            "scopeLevel": "TENANT_SHARED",
            "records": [],
        }
        for name in ("purchaseOrders", "receipts", "qualityInspections")
    }
    old = {
        x["id"]: x for x in (previous or {}).get("resources", {}).get("purchaseOrders", {}).get("records", [])
    }
    lookup = {}
    for row in normalize_rows("purchase-orders", purchases):
        if row.get("tenant_id") != profile["sourceTenantId"] or row.get("status_text") in {
            "已取消",
            "已作废",
        }:
            continue
        lines = row.get("item_list") or []
        for line in lines:
            sku = line.get("sku")
            if not sku:
                continue
            pid = "purchase:" + str(row["order_sn"]) + ":" + str(sku)
            item = {
                "id": pid,
                "sku": str(sku),
                "warehouseId": str(row.get("warehouse_name") or ""),
                "status": {
                    "待到货": "OPEN",
                    "待下单": "OPEN",
                    "已完成": "CLOSED",
                    "已收货": "RECEIVED_COMPLETE",
                }.get(row.get("status_text"), "UNKNOWN"),
                "eta": time_for(row.get("planned_arrival"), profile, row.get("warehouse_name"), "warehouse"),
                "previousEta": time_for(row.get("previous_eta"), profile, row.get("warehouse_name"), "warehouse") if row.get("previous_eta") else old.get(pid, {}).get("eta"),
            }
            for src, dst in (
                ("quantity", "orderedQty"),
                ("pending_qty", "pendingQty"),
                ("received_qty", "receivedQty"),
            ):
                value = line.get(src) if len(lines) > 1 else line.get(src, row.get(src))
                if value is not None:
                    item[dst] = number(value)
            if isinstance(row.get("required_documents"), list):
                item["requiredDocuments"] = row["required_documents"]
            groups["purchaseOrders"]["records"].append(item)
            lookup[(str(row["order_sn"]), str(sku))] = pid
    unlinked = 0
    for row in normalize_rows("inbound-orders", inbounds):
        if row.get("tenant_id") != profile["sourceTenantId"] or not row.get("purchase_order_sn"):
            continue
        lines = row.get("item_list") or []
        for index, line in enumerate(lines):
            sku = str(line.get("sku") or "")
            pid = lookup.get((str(row.get("purchase_order_sn")), sku))
            if not pid:
                unlinked += 1
                reference = row.get("purchase_order_sn")
                pid = "purchase:" + str(reference) + ":" + sku if reference else None
            rid = "receipt:" + str(row["id"]) + ":" + str(index)
            item = {
                "id": rid,
                "purchaseId": pid,
                "sku": sku,
                "warehouseId": str(row.get("warehouse_name") or ""),
                "occurredAt": time_for(
                    row.get("actual_received_at"), profile, row.get("warehouse_name"), "warehouse"
                ),
            }
            if row.get("status_text") == "已入库" and line.get("quantity") is not None:
                item["receivedQty"] = number(line["quantity"])
            for src, dst in (("available_qty", "acceptedQty"), ("defective_qty", "rejectedQty")):
                value = line.get(src) if len(lines) > 1 else line.get(src, row.get(src))
                if value is not None:
                    item[dst] = number(value)
            inspected = (
                line.get("inspected_qty")
                if len(lines) > 1
                else line.get("inspected_qty", row.get("inspected_qty"))
            )
            if (
                inspected is not None
                and item.get("receivedQty") is not None
                and Decimal(item["receivedQty"]) >= Decimal(str(inspected))
            ):
                item["pendingInspectionQty"] = number(Decimal(item["receivedQty"]) - Decimal(str(inspected)))
            groups["receipts"]["records"].append(item)
            qc = {
                "id": "qc:" + rid,
                "receiptId": rid,
                "sku": sku,
                "status": str(row.get("qc_status") or "UNKNOWN"),
            }
            if inspected is not None:
                qc["inspectedQty"] = str(inspected)
            if item.get("rejectedQty") is not None:
                qc["defectiveQty"] = item["rejectedQty"]
            groups["qualityInspections"]["records"].append(qc)
    if unlinked:
        groups["receipts"]["reason"] += "; UNLINKED_RECEIPT_LINES=" + str(unlinked)
    return groups
