"""Bounded ERP form access. Write routes are selected by code, never by document text."""

import copy
import re
import time
from contextlib import asynccontextmanager
import httpx
from commerce_hub.foundation.clock import digest, iso, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.modules.integrations.adapters.erp_normalization import integer, source_datetime
from .client import ErpClient
from .operations import load_operations_profile, authorize_profile, authorize_shared_supply


RESOURCES = {"purchase-orders", "supplier-deliveries", "inbound-orders", "outbound-orders", "shipping-plans",
             "shipments", "warehouses", "stock-counts", "inventory", "products", "finance",
             "logistics-directory", "freight-quote", "freight-rules", "stock/ledger", "stock/transfers"}
CONTEXT_RESOURCES = {"record-context/supplier-deliveries"}


class FormClient(ErpClient):
    max_calls = 80
    max_seconds = 90
    request_seconds = 12
    read_resources = ErpClient.read_resources | RESOURCES | CONTEXT_RESOURCES
    detail_resources = ErpClient.detail_resources | RESOURCES | CONTEXT_RESOURCES

    async def write(self, method, path, body):
        # Methods/paths are constructed only by FormGateway's fixed business operations.
        if not self.settings.business_forms_erp_write_enabled:
            raise HubError("ERP_WRITE_DISABLED", 403)
        allowed = method == "POST" and re.fullmatch(
            r"/api/v1/(?:(?:inbound-orders|outbound-orders|shipping-plans|warehouses|finance|stock-counts)"
            r"|workflows/shipping-plans/[1-9][0-9]*/submit|workflows/supplier-deliveries/[1-9][0-9]*/(?:receive|inspect)"
            r"|stock/outbound-orders/(?:confirm|receive-transfer)|stock-counts/[1-9][0-9]*/(?:submit|post))", path)
        allowed = allowed or method == "PUT" and re.fullmatch(r"/api/v1/(?:warehouses|shipments|stock-counts)/[1-9][0-9]*", path)
        if not allowed:
            raise HubError("ERP_ENDPOINT_DENIED", 403)
        if not self.access_token:
            await self._authenticate()
        remaining = self.max_seconds - (time.monotonic() - self.started)
        if self.calls >= self.max_calls or remaining <= 0:
            raise HubError("ERP_BATCH_LIMIT", 409)
        self.calls += 1
        try:
            response = await self.http.request(method, self.base + path, json=body,
                headers={"Authorization": "Bearer " + self.access_token}, timeout=min(15, remaining))
        except httpx.HTTPError:
            raise HubError("ERP_RESULT_UNCERTAIN", 409) from None
        if len(response.content) > 2 * 1024 * 1024:
            raise HubError("ERP_RESULT_UNCERTAIN", 409)
        try:
            data = response.json()
        except ValueError:
            raise HubError("ERP_RESULT_UNCERTAIN", 409) from None
        if response.status_code not in {200, 201} or not isinstance(data, dict):
            raise HubError("ERP_WRITE_REJECTED" if response.status_code < 500 else "ERP_RESULT_UNCERTAIN", 409,
                           erpHttpStatus=response.status_code)
        return unwrap(data)


def unwrap(data):
    if not isinstance(data, dict):
        raise HubError("ERP_ENVELOPE_INVALID", 409)
    if "code" in data:
        if data["code"] != 0 or not isinstance(data.get("data"), dict):
            raise HubError("ERP_WRITE_REJECTED", 409)
        return data["data"]
    return data


def safe_row(resource, row):
    # Form sources contain no customer text, addresses or arbitrary nested context.
    keys = {"id", "tenant_id", "updated_at", "created_at", "revision", "ledger_version", "store_id", "store_name",
        "platform", "site", "warehouse_id", "warehouse_name", "to_warehouse_name", "name", "warehouse_code",
        "warehouse_type", "country", "manager", "status_text", "state", "order_sn", "purchase_order_sn", "supplier_name",
        "delivery_no", "total_qty", "received_qty", "pending_qty", "quantity", "type", "purchase_unit_price",
        "qc_status", "inspection_type", "tracking_no", "logistics_provider", "plan_no", "channel", "destination", "shipment_id",
        "etd", "eta", "approval_status", "locked_quantity", "carrier", "logistics_channel", "box_count", "total_weight",
        "total_volume", "expected_ship_date", "expected_arrival_date", "reference_no", "currency", "amount", "occurred_at",
        "sku", "batch_no", "wid", "available", "defective", "unavailable_other", "reason", "count_no", "approved_by", "posted_at"}
    out = {k: copy.deepcopy(v) for k, v in row.items() if k in keys}
    line_keys = {"sku", "quantity", "qty", "received_qty", "pending_qty", "available_qty", "defective_qty", "unit_price",
        "purchase_unit_price", "batch_no", "inventory_id", "store_id", "fnsku", "good", "defective", "delta_good", "delta_defective"}
    for name in ("item_list", "counts", "lines"):
        if isinstance(row.get(name), list):
            out[name] = [{k: copy.deepcopy(v) for k, v in line.items() if k in line_keys}
                         for line in row[name] if isinstance(line, dict)]
    if resource == "stock-counts":
        out["snapshot"] = canonical_snapshot(row.get("snapshot"))
        out["totals"] = row.get("totals")
    for name in ("stock_posting", "transfer"):
        if isinstance(row.get(name), dict):
            out[name] = {k: copy.deepcopy(v) for k, v in row[name].items()
                         if k in {"state", "revision", "posted_at", "received_at", "destination_id"}}
    return out


def canonical_snapshot(snapshot):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("rows"), list):
        raise HubError("FORM_COUNT_SNAPSHOT_REQUIRED", 409)
    rows = []
    for row in snapshot["rows"]:
        item = {k: integer(row.get(k)) for k in ("id", "quantity", "available", "defective", "unavailable_other", "revision", "ledger_version")}
        item.update({"sku": row.get("sku"), "batch_no": row.get("batch_no"), "updated_at": source_datetime(row.get("updated_at"))})
        if any(item[k] is None for k in ("id", "quantity", "available", "defective", "unavailable_other", "revision", "ledger_version", "sku", "updated_at")):
            raise HubError("FORM_COUNT_SNAPSHOT_INCOMPLETE", 409)
        rows.append(item)
    if len({r["id"] for r in rows}) != len(rows):
        raise HubError("FORM_COUNT_SNAPSHOT_INCOMPLETE", 409)
    return {"warehouse_id": integer(snapshot.get("warehouse_id")), "warehouse_name": snapshot.get("warehouse_name"),
            "rows": sorted(rows, key=lambda r: r["id"])}


class FormGateway:
    def __init__(self, c, scope, store_id, shared=False):
        self.c, self.scope, self.store_id, self.shared = c, scope, store_id, shared
        self.profile = load_operations_profile()
        # The ERP connection belongs to the approved tenant. Local workflow roles
        # may use it only for the exact pre-existing store mapping and their ACL.
        if self.profile.get("tenantId") != scope.tenant_id or self.profile.get("environment") != scope.environment:
            raise HubError("FORM_SCOPE_DENIED", 403)
        matches = [x for x in self.profile["stores"] if x["localStoreId"] == store_id]
        if len(matches) != 1 or store_id not in scope.store_ids:
            raise HubError("FORM_SCOPE_DENIED", 403)
        self.store = matches[0]
        self.store_ids = [x["localStoreId"] for x in self.profile["stores"]] if shared else [store_id]
        if not set(self.store_ids) <= set(scope.store_ids):
            raise HubError("FORM_SHARED_SCOPE_DENIED", 403)
        self.mapping_hash = digest(self.profile)

    async def __aenter__(self):
        self.client = await FormClient(self.c.settings).__aenter__()
        try:
            await self.authorize()
        except Exception:
            await self.client.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *args):
        await self.client.__aexit__(*args)

    async def authorize(self):
        CurrentAccess(self.c.db).check(self.scope.to_wire())
        if digest(load_operations_profile()) != self.mapping_hash:
            raise HubError("FORM_MAPPING_CHANGED", 409)
        me, shops = await self.client.me(), await self.client.page("store-authorizations")
        delegated = {**self.profile, "actorId": self.scope.actor_id}
        authorize_profile(delegated, self.scope.to_wire(), me, shops, self.store_id)
        if self.shared:
            authorize_shared_supply(delegated, self.scope.to_wire(), me, shops, self.store_ids)

    async def rows(self, resource, params=None, max_pages=10):
        if resource not in RESOURCES:
            raise HubError("FORM_SOURCE_DENIED", 400)
        rows, seen, total = [], set(), None
        for page in range(max_pages):
            data = unwrap(await self.client._get("/api/v1/" + resource, {**(params or {}), "limit": 100, "offset": page * 100}))
            if not isinstance(data.get("items"), list) or type(data.get("total")) is not int or data["total"] < 0:
                raise HubError("ERP_ENVELOPE_INVALID", 409)
            if data.get("offset") != page * 100 or data.get("limit") != 100 or len(data["items"]) > 100:
                raise HubError("ERP_PAGE_INCOMPLETE", 409)
            if total is not None and total != data["total"]:
                raise HubError("ERP_SOURCE_CHANGED", 409)
            total = data["total"]
            for row in data["items"]:
                if not isinstance(row, dict):
                    raise HubError("ERP_PAGE_INCOMPLETE", 409)
                row_id = row.get("record_id") if resource == "stock/transfers" else row.get("id")
                if not isinstance(row, dict) or type(row_id) is not int or row_id <= 0 or row_id in seen:
                    raise HubError("ERP_PAGE_INCOMPLETE", 409)
                seen.add(row_id)
                rows.append(row)
            if len(rows) == total:
                return rows
            if len(data["items"]) < 100 or len(rows) > total:
                raise HubError("ERP_PAGE_INCOMPLETE", 409)
        raise HubError("ERP_PAGE_LIMIT", 409)

    async def source(self, resource, identifier, *, full=False):
        if resource not in RESOURCES or type(identifier) is not int or identifier <= 0:
            raise HubError("FORM_SOURCE_DENIED", 400)
        raw = unwrap(await self.client._get(f"/api/v1/{resource}/{identifier}"))
        if raw.get("id") != identifier:
            raise HubError("ERP_IDENTITY_MISMATCH", 409)
        if raw.get("tenant_id") not in {None, self.profile["sourceTenantId"]}:
            raise HubError("FORM_SOURCE_DENIED", 403)
        if resource != "stock-counts" and raw.get("tenant_id") is None:
            raise HubError("FORM_SOURCE_DENIED", 403)
        local_ids = {x["erpStoreId"] for x in self.profile["stores"]}
        if raw.get("store_id") is not None and raw["store_id"] not in local_ids:
            raise HubError("FORM_SOURCE_DENIED", 403)
        if raw.get("store_name") and raw["store_name"] not in {x["store_name"] for x in self.profile["stores"]}:
            raise HubError("FORM_SOURCE_DENIED", 403)
        for line in raw.get("item_list") or []:
            if not isinstance(line, dict) or line.get("store_id") is not None and line["store_id"] not in local_ids:
                raise HubError("FORM_SOURCE_DENIED", 403)
        if not self.shared and resource == "shipping-plans" and raw.get("store_name") != self.store["store_name"]:
            raise HubError("FORM_SOURCE_DENIED", 403)
        if not self.shared and resource == "shipments":
            if not raw.get("shipment_id"):
                raise HubError("FORM_SHIPMENT_LINK_REQUIRED", 403)
            plans = await self.rows("shipping-plans", {"shipment_id": raw.get("shipment_id"), "match": "exact"})
            if not any(x.get("tenant_id") == self.profile["sourceTenantId"] and x.get("store_name") == self.store["store_name"]
                       and x.get("shipment_id") == raw.get("shipment_id") for x in plans):
                raise HubError("FORM_SHIPMENT_LINK_REQUIRED", 403)
        if resource == "stock-counts":
            current = await self.inventory_snapshot(raw.get("warehouse_id"))
            snapshot = canonical_snapshot(raw.get("snapshot"))
            if not {r["id"] for r in snapshot["rows"]} <= {r["id"] for r in current["rows"]}:
                raise HubError("FORM_COUNT_CONTAINS_OTHER_STORE", 403)
        return raw if full else safe_row(resource, raw)

    async def warehouses(self):
        return [safe_row("warehouses", x) for x in await self.rows("warehouses")
                if x.get("tenant_id") == self.profile["sourceTenantId"]]

    async def inventory_snapshot(self, warehouse_id):
        warehouses = [x for x in await self.warehouses() if x["id"] == warehouse_id]
        if len(warehouses) != 1:
            raise HubError("FORM_WAREHOUSE_UNKNOWN", 409)
        rows = await self.rows("inventory", {"wid": warehouse_id, "match": "exact"}, max_pages=30)
        allowed = {x["erpStoreId"] for x in self.profile["stores"]}
        if any(r.get("tenant_id") != self.profile["sourceTenantId"] or r.get("wid") != warehouse_id
               or r.get("store_id") not in {None, *allowed} for r in rows):
            raise HubError("FORM_COUNT_CONTAINS_OTHER_STORE", 403)
        fields = ("id", "sku", "batch_no", "quantity", "available", "defective", "unavailable_other", "revision", "ledger_version", "updated_at")
        return canonical_snapshot({"warehouse_id": warehouse_id, "warehouse_name": warehouses[0]["name"],
                "rows": [{k: row.get(k) for k in fields} for row in rows]})

    async def preflight(self, kind, values, source):
        await self.authorize()
        if source.get("mappingHash") != self.mapping_hash:
            raise HubError("FORM_MAPPING_CHANGED", 409)
        if source.get("resource"):
            latest = await self.source(source["resource"], source["id"])
            if digest(latest) != source.get("rowHash"):
                raise HubError("FORM_SOURCE_CHANGED", 409)
        else:
            latest = None
        warehouses = await self.warehouses()
        for key in ("warehouse_name", "to_warehouse_name"):
            if values.get(key) and len([w for w in warehouses if w.get("name") == values[key] and w.get("status_text") not in {"停用", "禁用"}]) != 1:
                raise HubError("FORM_WAREHOUSE_UNKNOWN", 409)
        if kind == "STOCK_COUNT":
            snapshot = await self.inventory_snapshot(values["warehouse_id"])
            if digest(snapshot) != source.get("inventoryHash"):
                raise HubError("FORM_STOCK_CHANGED", 409)
            if {x["inventory_id"] for x in values["item_list"]} != {x["id"] for x in snapshot["rows"]}:
                raise HubError("FORM_COUNT_ALL_BATCHES_REQUIRED", 409)
        if kind == "STOCK_ADJUSTMENT" and latest.get("state") != "approved":
            raise HubError("FORM_ERP_APPROVAL_REQUIRED", 409)
        if kind == "STOCK_ADJUSTMENT":
            # Enforce store attribution before posting any frozen warehouse count.
            await self.inventory_snapshot(latest["warehouse_id"])
        if kind in {"OUTBOUND_CONFIRM", "TRANSFER_RECEIVE", "SUPPLIER_RECEIPT"}:
            actual = {x["sku"]: x["quantity"] for x in values["item_list"]}
            expected = {x.get("sku"): integer(x.get("quantity", x.get("qty"))) for x in latest.get("item_list", [])}
            if not expected or actual != expected:
                raise HubError("FORM_FULL_RECEIPT_REQUIRED", 409)
        if kind == "SUPPLIER_RECEIPT" and (latest.get("inspection_type") == "供应商预检" or latest.get("status_text") != "未收货"):
            raise HubError("FORM_RECEIPT_STATE_INVALID", 409)
        outbound_states = {"待出库", "待处理"}
        if getattr(self.c.settings, 'erp_connection_id', 'TEACHING_ERP') != 'TEACHING_ERP':
            outbound_states |= {'待拣货', '拣货中'}
        if kind == "OUTBOUND_CONFIRM" and latest.get("status_text") not in outbound_states:
            raise HubError("FORM_OUTBOUND_STATE_INVALID", 409)
        if kind == "TRANSFER_RECEIVE":
            transfer = await self.transfer_state(source["id"])
            if not transfer or transfer.get("state") not in {"shipped", "in_transit"}:
                raise HubError("FORM_TRANSFER_STATE_INVALID", 409)
        if kind == "QUALITY_INSPECTION":
            actual = {x["sku"]: x["available_qty"] + x["defective_qty"] for x in values["item_list"]}
            expected = {x.get("sku"): integer(x.get("quantity")) for x in latest.get("item_list", [])}
            if not expected or actual != expected:
                raise HubError("FORM_INSPECTION_TOTAL_MISMATCH", 409)
        if kind == "INBOUND_ORDER":
            po = source.get("purchase")
            if not po:
                raise HubError("FORM_PURCHASE_LINK_REQUIRED", 409)
            current = await self.source("purchase-orders", po["id"])
            if digest(current) != digest(po):
                raise HubError("FORM_SOURCE_CHANGED", 409)
            if values["purchase_order_sn"] != po.get("order_sn") or values["supplier_name"] != po.get("supplier_name"):
                raise HubError("FORM_PURCHASE_LINK_REQUIRED", 409)
            if source.get("resource") == "supplier-deliveries" and latest.get("status_text") == "已收货":
                raise HubError("FORM_RECEIPT_ALREADY_LINKED", 409)
            purchase_states = {"待到货", "部分到货", "部分收货", "已下单"}
            if getattr(self.c.settings, 'erp_connection_id', 'TEACHING_ERP') != 'TEACHING_ERP':
                purchase_states.add('部分入库')
            if po.get("status_text") not in purchase_states:
                raise HubError("FORM_PURCHASE_STATE_INVALID", 409)
            original = {line.get("sku"): line for line in po.get("item_list", [])}
            for line in values["item_list"]:
                item = original.get(line["sku"])
                if item is None:
                    raise HubError("FORM_PURCHASE_LINE_MISMATCH", 409)
                pending = integer(item.get("pending_qty", po.get("pending_qty") if len(original) == 1 else None))
                if pending is None or line["quantity"] > pending:
                    raise HubError("FORM_PURCHASE_REMAINING_UNKNOWN", 409)
            if source.get("resource") == "supplier-deliveries":
                allocated = {x.get("sku"): integer(x.get("quantity")) for x in latest.get("item_list", [])}
                if {x["sku"]: x["quantity"] for x in values["item_list"]} != allocated:
                    raise HubError("FORM_FULL_RECEIPT_REQUIRED", 409)
        if kind in {"OUTBOUND_ORDER", "TRANSFER_ORDER", "SHIPPING_PLAN"}:
            for line in values["item_list"]:
                balances = await self.rows("inventory", {"sku": line["sku"], "warehouse_name": values["warehouse_name"], "match": "exact"})
                permitted = {None, self.store["erpStoreId"]} if not self.shared else {None, *(x["erpStoreId"] for x in self.profile["stores"])}
                balances = [r for r in balances if r.get("tenant_id") == self.profile["sourceTenantId"] and r.get("store_id") in permitted]
                if any(r.get("sku") != line["sku"] or r.get("warehouse_name") != values["warehouse_name"] for r in balances):
                    raise HubError("ERP_PAGE_INCOMPLETE", 409)
                amounts = [integer(r.get("available")) for r in balances]
                if not amounts or any(n is None for n in amounts) or sum(amounts) < line["quantity"]:
                    raise HubError("FORM_STOCK_INSUFFICIENT_OR_UNKNOWN", 409)
        await self.authorize()
        return {"checkedAt": iso(utcnow()), "mappingHash": self.mapping_hash}

    async def write(self, method, path, body):
        await self.authorize()
        return await self.client.write(method, path, body)

    async def detail(self, resource, identifier):
        return await self.source(resource, identifier, full=True)

    async def received_inbound(self, identifier):
        await self.source("supplier-deliveries", identifier)
        context = unwrap(await self.client._get(f"/api/v1/record-context/supplier-deliveries/{identifier}"))
        if context.get("record", {}).get("id") != identifier:
            raise HubError("ERP_IDENTITY_MISMATCH", 409)
        links = [r for r in context.get("related", []) if r.get("resource") == "inbound-orders"
                 and r.get("relationship") == "收货生成入库"]
        if len(links) != 1:
            raise HubError("ERP_RECEIVED_INBOUND_UNCONFIRMED", 409)
        return await self.source("inbound-orders", links[0]["id"])

    async def posting_evidence(self, identifier):
        return await self.rows("stock/ledger", {"resource": "outbound-orders", "record_id": identifier})

    async def transfer_state(self, identifier):
        transfers = await self.rows("stock/transfers", max_pages=10)
        return next((r for r in transfers if r.get("record_id") == identifier), None)

    async def find(self, resource, field, value):
        params = {"q": value} if resource == "stock-counts" else {field: value, "field": field, "match": "exact"}
        rows = await self.rows(resource, params)
        exact = [r for r in rows if r.get(field) == value]
        if len(exact) > 1:
            raise HubError("ERP_IDENTITY_MISMATCH", 409)
        return exact[0] if exact else None


@asynccontextmanager
async def gateway(c, scope, store_id, shared=False):
    if hasattr(c, "business_form_gateway_factory"):
        async with c.business_form_gateway_factory(scope, store_id, shared) as value:
            yield value
        return
    if c.settings.operations_source_mode != "erp-readonly":
        raise HubError("ERP_SOURCE_REQUIRED", 409)
    async with FormGateway(c, scope, store_id, shared) as value:
        yield value
