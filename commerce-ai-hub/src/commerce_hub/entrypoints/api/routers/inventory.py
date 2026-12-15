"""Authenticated read-only multidimensional inventory explorer API."""

from commerce_hub.modules.integrations.erp_connection import erp_system, dataset_kind
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Request
from sqlalchemy import select
from pydantic import BaseModel, ConfigDict, Field, model_validator
from commerce_hub.contracts.inventory import CompletionCenterQuery, InventoryQuery
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.identity import CurrentAccess, has_role
from commerce_hub.infrastructure.mysql import Actor, FactRecord
from commerce_hub.modules.integrations.inventory import (
    selected_stores,
    load_bundles,
    combine_bundles,
    publish_inventory,
    verify_inventory_origin,
    completed_bundles,
    bundle_version,
)
from commerce_hub.contracts.replenishment_inputs import ManualInputs
from commerce_hub.modules.domain.data_quality import freshness, row_fact, issues_for_fact
from commerce_hub.modules.domain.replenishment_inputs import input_fields


class CompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: str = Field(min_length=1, max_length=128)
    storeId: str = Field(min_length=1, max_length=128)
    warehouseId: str | None = Field(default=None, max_length=128)
    sourceVersion: str = Field(min_length=64, max_length=64)
    values: ManualInputs
    reason: str = Field(min_length=1, max_length=500)
    dateFrom: str
    dateTo: str
    safetyDays: int = Field(default=7, ge=0, le=30)


class AttributionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    issueId: str = Field(min_length=1, max_length=128)
    sourceHash: str = Field(min_length=64, max_length=64)
    sourceVersion: str = Field(min_length=64, max_length=64)
    captureStoreId: str = Field(min_length=1, max_length=128)
    storeId: str = Field(min_length=1, max_length=128)
    warehouseId: str = Field(min_length=1, max_length=128)
    sku: str = Field(min_length=1, max_length=128)
    quantity: Decimal = Field(ge=0, le=1e12)
    available: Decimal | None = Field(default=None, ge=0, le=1e12)
    eta: datetime | None = None
    reason: str = Field(min_length=1, max_length=500)


class CaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dateFrom: str
    dateTo: str
    storeIds: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def dates(self):
        InventoryQuery(dateFrom=self.dateFrom, dateTo=self.dateTo, storeIds=self.storeIds)
        if date.fromisoformat(self.dateTo) > datetime.now(ZoneInfo("Asia/Shanghai")).date():
            raise ValueError("future business date")
        return self


def options(bundle):
    p = bundle["resources"].get("products", {}).get("records", [])
    products = {r["productId"]: {"id": r["productId"], "name": r["productName"]} for r in p}
    # Counts describe distinct catalog variants, not stock quantities or a paged query.
    def tags(field, name_field=None):
        grouped = {}
        for row in p:
            if not row.get(field):
                continue
            value = row[field]
            tag = grouped.setdefault(value, {"id": value, "name": row.get(name_field) if name_field else value, "skus": set()})
            tag["skus"].add(row["sku"])
        return sorted(
            [{"id": k, "name": v["name"], "count": len(v["skus"])} for k, v in grouped.items()],
            key=lambda r: (-r["count"], r["name"]),
        )

    warehouse_tags = []
    inventory = bundle["resources"].get("inventory", {}).get("records", [])
    for warehouse in bundle["resources"].get("warehouses", {}).get("records", []):
        records = [r for r in inventory if r.get("warehouseId") == warehouse["id"]]
        updated = [r.get("updatedAt") or r.get("asOf") for r in records]
        updated = [v for v in updated if v]
        warehouse_tags.append({"id": warehouse["id"], "name": warehouse["name"],
            "count": len({r["sku"] for r in records if r.get("sku")}),
            "updatedAt": max(updated) if updated else None})
    warehouse_tags.sort(key=lambda r: (r["updatedAt"] or "", r["name"]), reverse=True)
    return {
        "products": sorted(products.values(), key=lambda r: (r["name"], r["id"])),
        "skus": sorted(
            {r["sku"] for g in bundle["resources"].values() for r in g.get("records", []) if r.get("sku")}
        ),
        "missingProductSkus": sorted(
            {r["sku"] for g in bundle["resources"].values() for r in g.get("records", []) if r.get("sku")}
            - {r["sku"] for r in p}
        ),
        "colors": sorted({r["color"] for r in p if r.get("color")}),
        "sizes": sorted({r["size"] for r in p if r.get("size")}),
        "warehouses": [
            {"id": r["id"], "name": r["name"]}
            for r in bundle["resources"].get("warehouses", {}).get("records", [])
        ],
        "quickTags": {"products": tags("productId", "productName"), "colors": tags("color"),
                      "sizes": tags("size"), "warehouses": warehouse_tags},
    }


async def configuration(c, scope):
    ids = selected_stores(c, scope)
    source = c.settings.operations_source_mode
    names = {s: s for s in ids}
    if source == "erp-readonly":
        from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile

        p = load_operations_profile()
        names = {
            s["localStoreId"]: s["platform"] + " · " + s["store_name"]
            for s in p["stores"]
            if s["localStoreId"] in ids
        }
    response = {
        "stores": [{"id": s, "name": names[s]} for s in ids],
        "sourceMode": source,
        "datasetKind": dataset_kind(c.settings) if source == "erp-readonly" else "SYNTHETIC_FIXTURE",
        "defaultDateFrom": c.settings.rp_erp_as_of[:7] + "-01",
        "defaultDateTo": c.settings.rp_erp_as_of,
        "captureRequired": False,
        "businessWrites": 0,
        "modelCalls": 0,
        "options": {"products": [], "skus": [], "colors": [], "sizes": [], "warehouses": []},
        "coverage": {},
        "notices": [],
    }
    if not ids:
        response.update(captureRequired=True, mappingRequired=True,
            erpManageUrl=c.settings.erp_base_url+'/manage',
            notices=['自有 ERP 尚未录入并映射店铺。请先在 ERP 数据维护页建立店铺、商品和仓库，再保存 Agent 店铺映射。'])
        return response
    # Verify today's selected identities before disclosing any cached options.
    if source == "erp-readonly":
        await verify_inventory_origin(
            c, scope, [{"mappingHash": digest(p), "storeIds": ids, "catalogScopeStoreIds": []}]
        )
    values, refs, missing = [], [], []
    recoverable = {
        "INVENTORY_CAPTURE_REQUIRED",
        "INVENTORY_MAPPING_CHANGED",
        "INVENTORY_CATALOG_SCOPE_DENIED",
        "INVENTORY_STORE_DENIED",
        "SOURCE_REVOKED",
    }
    for sid in ids:
        try:
            store_values, store_refs = load_bundles(c, scope, [sid])
            await verify_inventory_origin(c, scope, store_values)
        except HubError as error:
            if error.code not in recoverable:
                raise
            missing.append(sid)
            response["notices"].append(sid + ": " + error.code + "；请只读刷新当前授权数据")
        else:
            values.extend(store_values)
            refs.extend(store_refs)
    response["captureRequired"] = bool(missing)
    response["captureRequiredStoreIds"] = missing
    if not values:
        return response
    bundle = combine_bundles(values)
    response.update(
        options=options(bundle),
        coverage={
            s: {
                k: {
                    "status": g["status"],
                    "coverage": g["coverage"],
                    "reason": g["reason"],
                    "records": len(g["records"]),
                }
                for k, g in v["resources"].items()
            }
            for v in values
            for s in v["storeIds"]
        },
        stockObservedAt=bundle["stockObservedAt"],
        capturedAt=bundle["capturedAt"],
        freshness=freshness(min(v["capturedAt"] for v in values), c.settings.replenishment_max_age_minutes),
        snapshots=refs,
        normalization={s: v.get("normalization") for v in values for s in v["storeIds"]},
        notices=response["notices"] + bundle["notices"],
    )
    response["defaultDateFrom"] = bundle["salesWindow"]["fromDate"]
    response["defaultDateTo"] = bundle["salesWindow"]["toDate"]
    if source == "fixture":
        response["notices"].append("当前为固定演示样本，没有ERP采集时间。")
    CurrentAccess(c.db).check(scope.to_wire())
    return response


def build_inventory_router(c):
    router = APIRouter(prefix="/api/v1/replenishment/inventory", tags=["product-inventory"])

    @router.get("/config")
    async def config(request: Request):
        scope = require_session(request, c.auth, c.settings)
        result = await configuration(c, scope)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/capture")
    async def capture(body: CaptureRequest, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        ids = selected_stores(c, scope, body.storeIds)
        with c.db.uow() as session:
            if not has_role(session.get(Actor, scope.actor_id), "ANALYST"):
                raise HubError("ACTION_ROLE_DENIED", 403)
        if c.settings.operations_source_mode != "erp-readonly":
            raise HubError("INVENTORY_FIXTURE_WINDOW_FIXED", 409)
        from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import (
            InventoryClient,
            collect_inventory,
        )
        from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile

        profile = load_operations_profile()
        async with InventoryClient(c.settings) as client:
            bundles = await collect_inventory(
                client, profile, scope.to_wire(), ids, body.dateFrom, body.dateTo
            )
            await verify_inventory_origin(c, scope, bundles, client=client)
            calls = client.calls
        require_session(request, c.auth, c.settings)
        refs = [publish_inventory(c, scope, bundle) for bundle in bundles]
        return {
            "snapshots": refs,
            "httpCalls": calls,
            "businessWrites": 0,
            "modelCalls": 0,
            "coverage": {
                b["storeIds"][0]: {
                    k: {
                        "status": g["status"],
                        "coverage": g["coverage"],
                        "reason": g["reason"],
                        "records": len(g["records"]),
                    }
                    for k, g in b["resources"].items()
                }
                for b in bundles
            },
        }

    @router.post("/query")
    async def query(body: InventoryQuery, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        ids = selected_stores(c, scope, body.storeIds)
        values, refs = load_bundles(c, scope, ids, body.dateFrom, body.dateTo)
        await verify_inventory_origin(c, scope, values)
        from commerce_hub.modules.domain.inventory.query import query_inventory

        data = body.model_dump()
        data["storeIds"] = ids
        result = query_inventory(combine_bundles(completed_bundles(c, scope, values, refs)), data)
        result["source"].update({"snapshots": refs, "businessWrites": 0, "modelCalls": 0})
        if not refs:
            result["source"]["snapshots"] = [
                {"storeId": sid, "version": bundle_version(b, [])} for b in values for sid in b["storeIds"]
            ]
        result["source"]["freshness"] = freshness(
            min(v["capturedAt"] for v in values), c.settings.replenishment_max_age_minutes
        )
        if c.settings.operations_source_mode == "fixture":
            result["source"]["freshness"] = {"status": "DEMO", "capturedAt": None, "reason": None}
        require_session(request, c.auth, c.settings)
        # A capture that completed during source verification invalidates the old read.
        _, fresh = load_bundles(c, scope, ids, body.dateFrom, body.dateTo)
        if [r["version"] for r in refs] != [r["version"] for r in fresh]:
            raise HubError("SOURCE_CHANGED", 409)
        return result

    @router.post("/completion-center")
    async def completion_center(body: CompletionCenterQuery, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        ids = selected_stores(c, scope, body.storeIds)
        values, refs = load_bundles(c, scope, ids, body.dateFrom, body.dateTo)
        await verify_inventory_origin(c, scope, values)
        from commerce_hub.modules.domain.inventory.query import query_inventory

        enriched = completed_bundles(c, scope, values, refs)
        rows = []
        for bundle in enriched:
            data = {**body.model_dump(), "storeIds": bundle["storeIds"],
                    "dateFrom": body.dateFrom or bundle["salesWindow"]["fromDate"],
                    "dateTo": body.dateTo or bundle["salesWindow"]["toDate"]}
            result = query_inventory(bundle, data, incomplete_only=True, paginate=False)
            rows.extend(result["rows"])
        rows.sort(key=lambda r: (str(r.get("productId") or r["sku"]), str(r.get("color") or ""),
                                 str(r.get("size") or ""), r["id"]))
        total = len(rows)
        page_rows = rows[(body.page - 1) * body.pageSize:body.page * body.pageSize]
        items = []
        for row in page_rows:
            fact = row_fact(row)
            b = next(b for b in values if row["storeId"] in b["storeIds"])
            items.append(
                {
                    "sku": row["sku"],
                    "storeId": row["storeId"],
                    "storeName": row.get("storeName"),
                    "productName": row.get("productName"),
                    "warehouseId": row["warehouseId"],
                    "warehouseName": row["warehouseName"],
                    "sourceVersion": bundle_version(b, refs),
                    "dateFrom": body.dateFrom or b["salesWindow"]["fromDate"],
                    "dateTo": body.dateTo or b["salesWindow"]["toDate"],
                    "fields": input_fields(fact),
                    "issues": issues_for_fact(fact),
                    "audit": row.get("manualInputAudit"),
                }
            )
        pending = list(
            {
                r["id"]: {
                    **r,
                    "captureStoreId": b["storeIds"][0],
                    "sourceVersion": bundle_version(
                        next(v for v in values if v["storeIds"] == b["storeIds"]), refs
                    ),
                }
                for b in enriched
                for r in b.get("attributionIssues", [])
            }.values()
        )
        require_session(request, c.auth, c.settings)
        _, fresh_refs = load_bundles(c, scope, ids, body.dateFrom, body.dateTo)
        if [r["version"] for r in refs] != [r["version"] for r in fresh_refs]:
            raise HubError("SOURCE_CHANGED", 409)
        return {
            "items": items,
            "pagination": {"page": body.page, "pageSize": body.pageSize, "totalRows": total,
                           "totalSkus": len({r["sku"] for r in rows}), "hasMore": body.page * body.pageSize < total},
            "attributionIssues": pending,
            "capturedAt": max(b["capturedAt"] for b in values),
            "freshness": freshness(
                min(b["capturedAt"] for b in values), c.settings.replenishment_max_age_minutes
            ),
            "businessWrites": 0,
            "modelCalls": 0,
        }

    @router.post("/attributions")
    async def attribute(body: AttributionRequest, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        selected_stores(c, scope, [body.captureStoreId, body.storeId])
        values, refs = load_bundles(c, scope, [body.captureStoreId])
        await verify_inventory_origin(c, scope, values)
        version = bundle_version(values[0], refs)
        if version != body.sourceVersion:
            raise HubError("SOURCE_CHANGED", 409)
        from commerce_hub.modules.integrations.replenishment_attribution import save_attribution

        require_session(request, c.auth, c.settings)
        saved = save_attribution(c, scope, values[0], version, body)
        return {"audit": saved, "recalculateRequired": True, "businessWrites": 0}

    @router.post("/completions")
    async def complete(body: CompletionRequest, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        ids = selected_stores(c, scope, [body.storeId])
        query = InventoryQuery(
            dateFrom=body.dateFrom,
            dateTo=body.dateTo,
            storeIds=ids,
            skus=[body.sku],
            safetyDays=body.safetyDays,
        )
        values, refs = load_bundles(c, scope, ids, body.dateFrom, body.dateTo)
        await verify_inventory_origin(c, scope, values)
        if bundle_version(values[0], refs) != body.sourceVersion:
            raise HubError("SOURCE_CHANGED", 409)
        from commerce_hub.modules.domain.inventory.query import query_inventory
        from commerce_hub.modules.integrations.data_completion import save_completion

        b = completed_bundles(c, scope, values, refs)[0]
        rows = query_inventory(b, query.model_dump())["rows"]
        row = next((r for r in rows if r["warehouseId"] == body.warehouseId), None)
        if not row:
            raise HubError("SKU_SCOPE_DENIED", 403)
        require_session(request, c.auth, c.settings)
        saved = save_completion(
            c,
            scope,
            b,
            body.sourceVersion,
            row,
            body.values.model_dump(mode="json", exclude_none=True),
            body.reason,
        )
        return {"audit": saved, "recalculateRequired": True, "businessWrites": 0}

    @router.get("/snapshots/{version}")
    async def evidence(version: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        if len(version) != 64 or any(x not in "0123456789abcdef" for x in version):
            raise HubError("SOURCE_NOT_FOUND", 404)
        ids = selected_stores(c, scope)
        system = (
            erp_system(c.settings, "PRODUCT_INVENTORY")
            if c.settings.operations_source_mode == "erp-readonly"
            else "SYNTHETIC_PRODUCT_INVENTORY"
        )
        with c.db.uow() as session:
            row = session.scalar(
                select(FactRecord).where(
                    FactRecord.tenant_id == scope.tenant_id,
                    FactRecord.environment == scope.environment,
                    FactRecord.store_id.in_(ids),
                    FactRecord.source_system == system,
                    FactRecord.kind == "PRODUCT_INVENTORY",
                    FactRecord.content_hash == version,
                )
            )
            if row is None:
                raise HubError("SOURCE_NOT_FOUND", 404)
            sid = row.store_id
        values, refs = load_bundles(c, scope, [sid])
        if refs[0]["version"] != version:
            raise HubError("SOURCE_CHANGED", 409)
        value = values[0]
        await verify_inventory_origin(c, scope, [value])
        require_session(request, c.auth, c.settings)
        _, fresh = load_bundles(c, scope, value["storeIds"])
        if not any(r["version"] == version for r in fresh):
            raise HubError("SOURCE_CHANGED", 409)
        return value

    return router
