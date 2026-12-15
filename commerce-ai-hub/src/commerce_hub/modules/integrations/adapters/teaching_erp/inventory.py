"""Bounded product inventory acquisition; no business writes or customer data persisted."""

from commerce_hub.modules.integrations.erp_connection import dataset_kind, own_erp

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal
from commerce_hub.foundation.clock import iso, utcnow, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.contracts.inventory import validate_inventory_bundle
from commerce_hub.modules.integrations.adapters.erp_normalization import (
    currency,
    fulfillment,
    normalize_rows,
    number,
    unit,
    business_date,
)
from .operations import OperationsClient, authorize_profile, normalization_report, source_time


class InventoryClient(OperationsClient):
    max_calls = 360
    max_seconds = 180
    read_resources = OperationsClient.read_resources | {"warehouses", "inventory-aging", "stock/balances", 'agent-facts', 'agent-coverage', 'open-supply'}

    async def read_all(self, resource, query, max_pages=110):
        if resource not in self.read_resources:
            raise HubError("ERP_ENDPOINT_DENIED", 409)
        allowed = {"store_id", "warehouse_id", "date_from", "date_to", "match", "warehouse_name", "sku", "view"}
        if set(query) - allowed:
            raise HubError("ERP_QUERY_DENIED", 409)
        result = []
        total = None
        seen = {}
        # The owner ERP supports larger bounded pages; keep the legacy contract at 100.
        limit = 500 if own_erp(getattr(self, 'settings', None)) else 100
        for page in range(max_pages):
            offset = page * limit
            if (
                getattr(self, "calls", 0) >= self.max_calls - 10
                or time.monotonic() - getattr(self, "started", time.monotonic()) >= self.max_seconds - 30
            ):
                return result, False, "ERP_FINAL_AUTH_BUDGET_RESERVED"
            try:
                data = await self._get("/api/v1/" + resource, {**query, "limit": limit, "offset": offset})
            except HubError as error:
                return result, False, error.code
            if (
                not isinstance(data.get("items"), list)
                or type(data.get("total")) is not int
                or data["total"] < 0
                or len(data["items"]) > limit
                or data.get("offset", offset) != offset
                or data.get("limit", limit) != limit
                or not all(isinstance(r, dict) for r in data["items"])
            ):
                return result, False, "ERP_ENVELOPE_INVALID"
            if total is not None and total != data["total"]:
                return result, False, "SOURCE_TOTAL_CHANGED"
            total = data["total"]
            for row in data["items"]:
                row = normalize_rows(resource, [row])[0]
                identity = row.get("record_id") if resource == "stock/transfers" else row.get("id")
                if identity is None:
                    return result, False, "SOURCE_STABLE_ID_MISSING"
                if resource == "sales-orders":
                    row = safe_sales_row(row)
                meaning = digest(row)
                if identity in seen:
                    return (
                        result,
                        False,
                        "SOURCE_ID_CONFLICT" if seen[identity] != meaning else "SOURCE_PAGE_DUPLICATE",
                    )
                seen[identity] = meaning
                result.append(row)
            if len(result) == total:
                return result, True, None
            if 0 < len(data["items"]) < limit and offset + len(data["items"]) < total:
                return result, False, "SOURCE_SHORT_PAGE"
            if not data["items"] or offset + len(data["items"]) > total:
                return result, False, "SOURCE_PAGE_INCOMPLETE"
        return result, False, "SOURCE_PAGE_LIMIT"


def safe_sales_row(row):
    header = {
        k: row.get(k)
        for k in (
            "id",
            "tenant_id",
            "store_id",
            "store_name",
            "platform",
            "site",
            "order_time",
            "fulfillment_status",
            "status_text",
            "shipping_warehouse",
        )
        if k in row
    }
    lines = row.get("item_list")
    header["item_list"] = (
        [
            {k: line.get(k) for k in ("sku", "quantity", "shipped_qty") if k in line}
            if isinstance(line, dict)
            else {}
            for line in lines
        ]
        if isinstance(lines, list)
        else None
    )
    return header


def project_products(rows, tenant):
    result = []
    for row in normalize_rows("products", rows):
        if row.get("tenant_id") != tenant or not row.get("sku"):
            continue
        sku = str(row["sku"])
        color = row.get("color") or None
        size = row.get("size") or None
        variant = str(row.get("name") or "产品名称未提供")
        name = variant
        suffix = " ".join(str(v) for v in (color, size) if v)
        if suffix and name.endswith(" " + suffix):
            name = name[: -len(suffix)].strip()
        item = {
            "id": str(row["id"]),
            "sku": sku,
            "productId": str(row.get("style") or "sku:" + sku),
            "productName": name,
            "variantName": variant,
            "color": color,
            "size": size,
            "category": row.get("category"),
            "supplierName": row.get("supplier_name"),
            "currency": currency(row.get("cost_currency")),
            "unit": unit(row.get("unit")),
        }
        for src, dst in (
            ("procurement_lead_days", "leadDays"),
            ("moq", "moq"),
            ("default_carton_qty", "pack"),
            ("cost", "unitCost"),
        ):
            item[dst] = number(row.get(src))
        result.append(item)
    return result


def _site(value):
    text = str(value or "").strip().casefold()
    return {"美国": "us", "usa": "us", "united states": "us"}.get(text, text)


def resolve_store(row, p, tenant, shops=None):
    """Resolve against this acquisition's complete, freshly authorized shop master."""
    if row.get("tenant_id") != tenant:
        return "OTHER" if row.get("tenant_id") is not None else "AMBIGUOUS"
    master = shops if shops is not None else [{"id": p["erpStoreId"], "tenant_id": tenant, **p}]
    fields = {"store_id": "id", "store_name": "store_name", "platform": "platform", "site": "site"}
    present = {k: row[k] for k in fields if row.get(k) not in (None, "")}
    if not present:
        return "AMBIGUOUS"

    def equal(key, left, right):
        return _site(left) == _site(right) if key == "site" else str(left) == str(right)

    candidates = [
        s
        for s in master
        if s.get("tenant_id") == tenant
        and all(equal(k, value, s.get(fields[k])) for k, value in present.items())
    ]
    if len(candidates) == 1:
        return "MATCH" if candidates[0]["id"] == p["erpStoreId"] else "OTHER"
    if candidates:
        return "AMBIGUOUS" if any(s["id"] == p["erpStoreId"] for s in candidates) else "OTHER"
    return (
        "AMBIGUOUS"
        if str(row.get("store_id")) == str(p["erpStoreId"]) or row.get("store_name") == p["store_name"]
        else "OTHER"
    )


def project_stock(rows, p, tenant, warehouses, observed, shops=None):
    result = []
    loss = 0
    for row in normalize_rows("inventory", rows):
        attribution = resolve_store(row, p, tenant, shops)
        if attribution != "MATCH":
            loss += attribution == "AMBIGUOUS"
            continue
        wh = warehouses.get(row.get("wid"))
        if not row.get("sku") or not wh or row.get("warehouse_name") and row["warehouse_name"] != wh["name"]:
            loss += 1
            continue
        result.append(
            {
                "id": str(row["id"]),
                "sku": str(row["sku"]),
                "storeId": p["localStoreId"],
                "warehouseId": str(row["wid"]),
                "stock": number(row.get("quantity")),
                "available": number(row.get("available")),
                "asOf": source_time(row.get("as_of"), "") or observed,
                "unit": None,
                "revision": row.get("revision"),
                "ledgerVersion": row.get("ledger_version"),
            }
        )
        for key in ('reserved', 'frozen'):
            if row.get(key) is not None:
                result[-1][key] = number(row[key])
        if row.get('defective') is not None and row.get('unavailable_other') is not None:
            result[-1]['unsellable'] = number(Decimal(str(row['defective']))+Decimal(str(row['unavailable_other'])))
    return result, loss


def same_stock_version(left, right):
    """Match explicit owner inventory versions; a missing version never proves consistency."""
    return all(left.get(k) is not None and right.get(k) is not None
               and str(left[k]) == str(right[k]) for k in ("revision", "ledger_version"))


def fulfillment_state(value):
    return fulfillment(value)


def summarize_sales(rows, p, tenant, warehouse_names, start, end, complete, shops=None):
    groups = {}
    unknown = set()
    seen = {}
    for row in normalize_rows("sales-orders", rows):
        attribution = resolve_store(row, p, tenant, shops)
        if attribution != "MATCH":
            if attribution == "AMBIGUOUS":
                lines = row.get("item_list")
                if not isinstance(lines, list) or not lines:
                    unknown.add("*")
                else:
                    for line in lines:
                        if isinstance(line, dict) and line.get("sku"):
                            unknown.add(str(line["sku"]))
                        else:
                            unknown.add("*")
            continue
        when = source_time(row.get("order_time"), "Asia/Shanghai")
        if when is None:
            unknown.add("*")
            continue
        day = datetime.fromisoformat(when).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        if day < start or day > end:
            continue
        if row.get("status_text") in {"已取消", "已作废"} or fulfillment_state(
            row.get("fulfillment_status")
        ) in {"cancelled", "canceled"}:
            continue
        state = fulfillment_state(row.get("fulfillment_status"))
        if state is None:
            state = {"已发货": "fulfilled", "待发货": "unfulfilled"}.get(row.get("status_text"))
        lines = row.get("item_list")
        if not isinstance(lines, list) or not lines:
            unknown.add("*")
            continue
        wid = warehouse_names.get(row.get("shipping_warehouse"))
        for index, line in enumerate(lines):
            if not isinstance(line, dict) or not line.get("sku"):
                unknown.add("*")
                continue
            sku = str(line["sku"])
            qty = number(line.get("quantity"))
            if wid is None or qty is None:
                unknown.add(sku)
                continue
            if state == "fulfilled":
                sold = Decimal(qty)
                opened = Decimal(0)
            elif state == "unfulfilled":
                sold = Decimal(0)
                opened = Decimal(qty)
            elif state in {"partial", "partially_fulfilled"} and number(line.get("shipped_qty")) is not None:
                sold = Decimal(number(line["shipped_qty"]))
                opened = Decimal(qty) - sold
                if opened < 0:
                    unknown.add(sku)
                    continue
            else:
                unknown.add(sku)
                continue
            identity = (row.get("id"), index)
            meaning = (sku, wid, number(sold), number(opened), day)
            if identity in seen:
                if seen[identity] != meaning:
                    unknown.update({sku, seen[identity][0]})
                continue
            seen[identity] = meaning
            key = (sku, wid)
            entry = groups.setdefault(key, {"sold": Decimal(0), "open": Decimal(0), "refs": []})
            entry["sold"] += sold
            entry["open"] += opened
            entry["refs"].append([str(row.get("id")), index, *meaning])
    result = []
    for (sku, wid), value in sorted(groups.items()):
        good = complete and sku not in unknown and "*" not in unknown
        result.append(
            {
                "id": digest([p["localStoreId"], sku, wid, start, end]),
                "sku": sku,
                "warehouseId": wid,
                "storeId": p["localStoreId"],
                "soldQty": number(value["sold"]),
                "openDemandQty": number(value["open"]),
                "fromDate": start,
                "toDate": end,
                "sourceRows": str(len(value["refs"])),
                "sourceHash": digest(sorted(value["refs"], key=str)),
                "coverage": "COMPLETE" if good else "PARTIAL",
                "reason": None if good else "SALES_SCOPE_OR_PAGINATION_GAP",
            }
        )
    return result, unknown


def group(records, complete, reason=None):
    return {
        "status": "AVAILABLE",
        "coverage": "COMPLETE" if complete else "PARTIAL",
        "reason": reason,
        "records": records,
    }


def unavailable(reason):
    return {"status": "UNAVAILABLE", "coverage": "PARTIAL", "reason": reason, "records": []}


def maintained_sales_window(facts, inventory, chosen, start, end):
    """Choose a fully maintained owner period for automatic refresh only."""
    expected = {
        (p["erpStoreId"], row["warehouseId"], row["sku"])
        for p in chosen for row in inventory[p["localStoreId"]]
    }
    if not expected or any(not inventory[p["localStoreId"]] for p in chosen):
        return start, end
    periods = {}
    for row in facts:
        key = (row.get("store_id"), str(row.get("warehouse_id")), row.get("sku"))
        if row.get("kind") != "sales" or key not in expected:
            continue
        first, last = row.get("period_start"), row.get("period_end")
        try:
            days = (date.fromisoformat(last) - date.fromisoformat(first)).days
        except (ValueError, TypeError):
            continue
        if not 0 <= days < 365 or last > end:
            continue
        period = periods.setdefault((first, last), {})
        if key in period:
            period[key] = False
            continue
        quantities = [number(row.get(field)) for field in ("sold_qty", "open_demand_qty")]
        period[key] = all(q is not None and 0 <= Decimal(q) <= Decimal("1e12") for q in quantities)
    complete = [window for window, records in periods.items()
                if set(records) == expected and all(records.values())]
    if (start, end) in complete:
        return start, end
    return max(complete, key=lambda window: (window[1], window[0])) if complete else (start, end)


async def collect_inventory(client, profile, wire, store_ids, start, end, *, prefer_maintained_window=False):
    me = await client.me()
    shops = await client.page("store-authorizations")
    shops = normalize_rows("store-authorizations", shops)
    chosen = [authorize_profile(profile, wire, me, shops, sid) for sid in store_ids]
    contributors = [r["localStoreId"] for r in profile["stores"]]
    global_catalog = {r["id"] for r in shops if r.get("tenant_id") == profile["sourceTenantId"]} == {
        r["erpStoreId"] for r in profile["stores"]
    } and set(contributors) <= set(wire["storeIds"])
    if global_catalog:
        try:
            for sid in contributors:
                authorize_profile(profile, wire, me, shops, sid)
        except HubError:
            global_catalog = False
    if not global_catalog:
        contributors = list(store_ids)
    observed = iso(utcnow())
    tenant = profile["sourceTenantId"]
    warehouse_rows, wh_ok, wh_reason = await client.read_all("warehouses", {}, 10)
    warehouse_rows = normalize_rows("warehouses", warehouse_rows)
    warehouses = {r["id"]: r for r in warehouse_rows if r.get("tenant_id") == tenant and r.get("name")}
    names = {
        r["name"]: str(r["id"])
        for r in warehouses.values()
        if sum(x["name"] == r["name"] for x in warehouses.values()) == 1
    }
    inventory = {}
    inv_metadata = {}
    raw_inventory = {}
    for p in chosen:
        raw, ok, reason = await client.read_all(
            "inventory", {"store_id": str(p["erpStoreId"]), "match": "exact"}, 30
        )
        raw = normalize_rows("inventory", raw)
        raw_inventory[p["localStoreId"]] = raw
        norm, loss = project_stock(raw, p, tenant, warehouses, observed, shops)
        inventory[p["localStoreId"]] = norm
        inv_metadata[p["localStoreId"]] = (
            ok and wh_ok and not loss,
            reason or wh_reason or ("IN_SCOPE_NORMALIZATION_LOSS=" + str(loss) if loss else None),
        )
    if global_catalog:
        catalog, cat_ok, cat_reason = await client.read_all("products", {}, 30)
    else:
        catalog = []
        cat_ok = False
        cat_reason = "仅包含已授权店铺库存可关联的SKU；完整款色码需核实产品归属或补充店铺授权"
        owned_skus = sorted({r["sku"] for rows in inventory.values() for r in rows})
        for sku in owned_skus:
            raw, ok, reason = await client.read_all("products", {"sku": sku, "match": "exact"}, 5)
            raw = normalize_rows("products", raw)
            catalog.extend(r for r in raw if r.get("sku") == sku)
            if not ok:
                cat_reason += "; " + str(reason)
                break
    products = project_products(catalog, tenant)
    product_units = {}
    for product in products:
        product_units.setdefault(product["sku"], set()).add(product.get("unit"))
    for stock_rows in inventory.values():
        for row in stock_rows:
            units = product_units.get(row["sku"], set())
            row["unit"] = next(iter(units)) if len(units) == 1 else None
    own = own_erp(getattr(client, 'settings', None))
    supplemental, supplemental_ok, coverage = [], False, []
    if own:
        supplemental, supplemental_ok, _ = await client.read_all('agent-facts', {}, 120)
        coverage, coverage_ok, _ = await client.read_all('agent-coverage', {}, 30)
        supplemental_ok = supplemental_ok and coverage_ok
    requested_window = (start, end)
    if prefer_maintained_window and supplemental_ok:
        start, end = maintained_sales_window(supplemental, inventory, chosen, start, end)
    # Full bounded raw scan; only de-identified grouped quantities are retained.
    sales, sales_ok, sales_reason = await client.read_all(
        "sales-orders", {"date_from": start, "date_to": end, "match": "exact"}, 110
    )
    sales = normalize_rows("sales-orders", sales)
    balances, bal_ok, bal_reason = await client.read_all("stock/balances", {}, 20)
    balances = normalize_rows("stock/balances", balances)
    aging, age_ok, age_reason = await client.read_all("inventory-aging", {}, 20)
    aging = normalize_rows("inventory-aging", aging)
    # Only explicitly authorized shared procurement is read; local allocation remains unknown.
    from .operations import shared_supply_allowed, authorize_shared_supply

    shared_ok = shared_supply_allowed(profile, wire, shops)
    purchases, transfers, po_ok, tr_ok = [], [], False, False
    if shared_ok:
        authorize_shared_supply(profile, wire, me, shops, [p["localStoreId"] for p in profile["stores"]])
        supply_end = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        supply_start = supply_end - timedelta(days=180)
        purchases, po_ok, _ = await client.read_all("purchase-orders", {"date_from": supply_start.isoformat(), "date_to": supply_end.isoformat()}, 30)
        purchases = normalize_rows("purchase-orders", purchases)
        # This API only accepts a created-date range. A bounded scan cannot prove
        # that no older open purchase exists; effective supply needs confirmation.
        po_ok = False
        transfers, tr_ok, _ = await client.read_all("stock/transfers", {}, 30)
        transfers = normalize_rows("stock/transfers", transfers)

    def unique_index(rows):
        index, bad = {}, set()
        for row in rows:
            key = str(row.get("id"))
            if key in index and index[key] != row:
                bad.add(key)
            index[key] = row
        return {k: v for k, v in index.items() if k not in bad}

    balance_index = unique_index(balances)
    age_index = unique_index(aging)
    result = []
    for p in chosen:
        sid = p["localStoreId"]
        stock = inventory[sid]
        from .attribution import project_arrivals

        arrivals, attribution_issues, arrivals_ok = project_arrivals(
            purchases, transfers, profile, shops, warehouses, sid, po_ok and tr_ok
        )
        for raw in raw_inventory[sid]:
            attribution = resolve_store(raw, p, tenant, shops)
            if attribution == "AMBIGUOUS" or (
                attribution == "MATCH"
                and (not raw.get("sku") or raw.get("wid") not in warehouses)
            ):
                attribution_issues.append({"id": digest([sid if attribution == "MATCH" else "TENANT_SHARED", "inventory", raw.get("id")]),
                                           "sourceType": "inventory", "sourceId": str(raw.get("id")),
                                           "sku": raw.get("sku"), "storeId": sid if attribution == "MATCH" else "TENANT_SHARED",
                                           "warehouseId": str(raw["wid"]) if raw.get("wid") in warehouses else None,
                                           "reason": "库存SKU、店铺或仓库关联未知，请核对来源", "status": "PENDING",
                                           "sourceHash": digest([raw.get(k) for k in ("id", "sku", "wid", "quantity", "available", "store_id", "warehouse_name")])})
        stock_idx = {r["id"]: r for r in stock}
        batches = []
        for raw in raw_inventory[sid]:
            target = stock_idx.get(str(raw.get("id")))
            if not target:
                continue

            def linked(other):
                return (
                    other
                    and other.get("sku") == raw.get("sku")
                    and other.get("batch_no") == raw.get("batch_no")
                    and other.get("warehouse_name") == raw.get("warehouse_name")
                )

            balance = balance_index.get(target["id"])
            if (
                bal_ok
                and linked(balance)
                and number(balance.get("quantity")) == target["stock"]
                and (source_time(balance.get("as_of"), "") == target["asOf"]
                     or own and same_stock_version(raw, balance))
            ):
                defective, other = number(balance.get("defective")), number(balance.get("unavailable_other"))
                if defective is not None and other is not None:
                    target["unsellable"] = number(Decimal(defective) + Decimal(other))
            age = age_index.get(target["id"])
            if linked(age) and str(age.get("wid")) == target["warehouseId"]:
                zone = profile.get("localTimezones", {}).get(raw.get("warehouse_name"), "")
                batches.append(
                    {
                        "id": target["id"],
                        "sku": target["sku"],
                        "warehouseId": target["warehouseId"],
                        "storeId": sid,
                        "remainingQty": number(age.get("quantity")),
                        "asOf": source_time(age.get("as_of"), ""),
                        "receivedAt": source_time(age.get("entry_time"), zone),
                        "ageDays": number(age.get("age_days")),
                        "revision": age.get("revision"),
                        "ledgerVersion": age.get("ledger_version"),
                        "sourceReason": age.get("reason"),
                    }
                )
        summaries, unknown = summarize_sales(sales, p, tenant, names, start, end, sales_ok, shops)
        known = {(r["sku"], r["warehouseId"]) for r in summaries}
        for row in stock:
            key = (row["sku"], row["warehouseId"])
            if key in known:
                continue
            known.add(key)
            good = sales_ok and "*" not in unknown and row["sku"] not in unknown
            summaries.append(
                {
                    "id": digest([sid, *key, start, end]),
                    "sku": key[0],
                    "warehouseId": key[1],
                    "storeId": sid,
                    "soldQty": "0" if good else None,
                    "openDemandQty": "0" if good else None,
                    "fromDate": start,
                    "toDate": end,
                    "sourceRows": "0",
                    "sourceHash": digest([]),
                    "coverage": "COMPLETE" if good else "PARTIAL",
                    "reason": None if good else "SALES_ATTRIBUTION_UNKNOWN",
                }
            )
        inv_ok, inv_reason = inv_metadata[sid]
        resources = {
            "products": group(
                products
                if global_catalog
                else [r for r in products if r["sku"] in {s["sku"] for s in stock}],
                cat_ok,
                cat_reason,
            ),
            "warehouses": group(
                [
                    {
                        "id": str(w["id"]),
                        "name": w["name"],
                        "timeZone": profile.get("localTimezones", {}).get(w["name"]),
                    }
                    for w in warehouses.values()
                ],
                wh_ok,
                wh_reason,
            ),
            "inventory": group(stock, inv_ok, inv_reason),
            "sales": group(
                summaries,
                sales_ok and not unknown,
                sales_reason or ("SOME_SKU_WAREHOUSE_SALES_UNASSIGNED" if unknown else None),
            ),
            "batches": group(batches, age_ok and inv_ok, age_reason),
            "arrivals": group(arrivals, arrivals_ok, None if arrivals_ok else
                              "在途读取或店仓归属不完整，未核实记录已进入待处理清单"),
            "losses": unavailable("缺少可核实报损来源；次品和不可用库存不等于损耗"),
            "history": unavailable("当前库存接口不提供所选期间期初期末历史库存"),
            "inbounds": unavailable("可售入库缺少逐仓逐店归属证据"),
            "quality": unavailable("质检/成熟投诉尚缺逐仓逐店SKU归属证据"),
        }
        if own:
            # Explicit owner facts can prove zero; an absent row cannot.
            selected_facts = [r for r in supplemental if r.get('store_id') == p['erpStoreId']]
            field_maps = {
                'sales': {'sold_qty': 'soldQty', 'open_demand_qty': 'openDemandQty', 'period_start': 'fromDate', 'period_end': 'toDate'},
                'arrivals': {'quantity': 'quantity', 'eta': 'eta', 'status': 'status'},
                'losses': {'quantity': 'quantity', 'occurred_at': 'occurredAt', 'status': 'status'},
                'history': {'stock': 'stock', 'available': 'available', 'as_of': 'asOf', 'unit': 'unit'},
                'inbounds': {'quantity': 'quantity', 'occurred_at': 'occurredAt', 'status': 'status'},
                'quality': {'inspected_qty': 'inspectedQty', 'defective_qty': 'defectiveQty', 'blocked': 'blocked'}}
            stock_keys = {(r['sku'], r['warehouseId']) for r in stock}
            for kind, fields in field_maps.items():
                facts = []
                for r in selected_facts:
                    if r.get('kind') != kind or r.get('warehouse_id') not in warehouses:
                        continue
                    if kind == 'sales' and (r.get('period_start') != start or r.get('period_end') != end):
                        continue
                    fact = {'id': 'owner:'+str(r['id']), 'sku': r['sku'], 'warehouseId': str(r['warehouse_id']), 'storeId': sid,
                            **{dst: r[src] for src, dst in fields.items() if r.get(src) is not None}}
                    if kind == 'history' and 'unit' in fact:
                        fact['unit'] = unit(fact['unit'])
                    if kind == 'history' and '用户授权指标演示' in str(r.get('proof') or ''):
                        fact['reason'] = str(r['proof'])
                    if kind == 'arrivals' and business_date(fact.get('eta')):
                        warehouse = warehouses[r['warehouse_id']]
                        fact['eta'] = source_time(fact['eta']+'T00:00:00',
                            profile.get('localTimezones', {}).get(warehouse['name'], ''))
                    if kind == 'sales':
                        if '用户授权模拟销量' in str(r.get('proof') or ''):
                            fact['reason'] = '此项销量为演示补齐的数据，请在正式采购前换成实际销售记录。'
                        fact.update(sourceRows='1', sourceHash=digest(r), coverage='COMPLETE' if r.get('sold_qty') is not None and r.get('open_demand_qty') is not None else 'PARTIAL')
                    facts.append(fact)
                keys = {(r['sku'], r['warehouseId']) for r in facts}
                explicit = bool(stock_keys) and stock_keys <= keys and supplemental_ok
                if facts:
                    resources[kind] = group(facts, explicit, None if explicit else '部分店仓SKU尚未人工填写补充事实')
                elif kind == 'sales':
                    # Pagination completeness alone does not prove the owner's initial import complete.
                    resources[kind] = group(summaries, False, '请录入所选期间实际销量与未发货需求，或在平台补录中心补齐')
                    for r in summaries:
                        declared = supplemental_ok and any(x.get('resource') == 'sales' and x.get('complete') is True
                            and x.get('store_id') == p['erpStoreId'] and str(x.get('warehouse_id')) == r['warehouseId']
                            and x.get('sku') == r['sku'] and x.get('period_start') == start and x.get('period_end') == end
                            for x in coverage)
                        # A missing sales fact stays unknown even when pagination succeeds.
                        if r['sourceRows'] == '0':
                            r['soldQty'], r['openDemandQty'] = None, None
                        r['coverage'] = 'COMPLETE' if declared and r['sourceRows'] != '0' else 'PARTIAL'
                    resources[kind]['coverage'] = 'COMPLETE' if summaries and all(r['coverage'] == 'COMPLETE' for r in summaries) else 'PARTIAL'
                if kind == 'arrivals' and not facts:
                    resources[kind]['coverage'] = 'PARTIAL'
        result.append(
            validate_inventory_bundle(
                {
                    "schemaVersion": "inventory-explorer-v1",
                    "tenantId": wire["tenantId"],
                    "environment": wire["environment"],
                    "storeIds": [sid],
                    "storeNames": {sid: p["store_name"]},
                    "catalogScopeStoreIds": contributors if global_catalog else [sid],
                    "catalogScopeMode": "TENANT" if global_catalog else "STORE_SKUS",
                    "sourceMode": "erp-readonly",
                    "datasetKind": dataset_kind(getattr(client, "settings", None)),
                    "mappingHash": digest(profile),
                    "stockObservedAt": observed,
                    "capturedAt": iso(utcnow()),
                    "salesWindow": {"fromDate": start, "toDate": end},
                    "resources": resources,
                    "attributionIssues": attribution_issues,
                    "normalization": normalization_report(client, profile, p, shared=shared_ok,
                                                          catalog_skus=None if global_catalog else {r["sku"] for r in stock}),
                    "notices": ([f"销量统计沿用最近已完整维护的期间 {start} 至 {end}；库存继续按本次最新读取结果更新。"]
                                if (start, end) != requested_window else []) + [
                        "库存按本次读取的最新记录显示；所选日期用于统计销量和损耗。",
                        "销量为已发货件数；未获退货实收证据，未净扣未证实退货。",
                        "属性仅按来源款式、颜色与尺码；缺失保持未知。",
                    ]
                    + (["部分缺失销量已按要求填入演示数据，商品详情会单独提示；正式采购前请核对实际销量。"]
                       if any("演示补齐" in str(r.get("reason") or "") for r in resources["sales"]["records"]) else [])
                    + (
                        []
                        if global_catalog
                        else [
                            "当前仅展示已授权库存可关联的商品目录，不代表全局全部款色码；未授权店铺不会接入。"
                        ]
                    ),
                }
            )
        )
    return result
