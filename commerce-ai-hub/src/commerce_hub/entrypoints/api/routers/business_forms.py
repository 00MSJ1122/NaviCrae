"""Platform document workflow endpoints; GET/approval never writes business data to ERP."""

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from urllib.parse import quote as quote_filename
from commerce_hub.contracts.business_forms import ExtractFormBody, EditFormBody, FormDecisionBody
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.clock import iso, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.teaching_erp.forms import gateway, unwrap


def build_business_forms_router(c):
    router = APIRouter(prefix="/api/v1/business-forms", tags=["business-forms"])

    @router.get("/catalog")
    def catalog(request: Request):
        return c.business_forms.catalog(require_session(request, c.auth, c.settings))

    @router.get("/references")
    async def references(request: Request, storeId: str, resource: str, sourceId: int | None = None):
        scope = require_session(request, c.auth, c.settings)
        allowed = {"warehouses", "purchase-orders", "supplier-deliveries", "outbound-orders", "shipping-plans", "shipments", "stock-counts"}
        if resource not in allowed:
            raise HubError("FORM_SOURCE_DENIED", 400)
        shared = resource not in {"shipping-plans", "shipments"}
        async with gateway(c, scope, storeId, shared) as erp:
            if sourceId is not None:
                rows = [await erp.source(resource, sourceId)]
            elif resource == "warehouses":
                rows = await erp.warehouses()
            else:
                # Avoid unbounded source browsing and accidental unrelated-store disclosure.
                raise HubError("FORM_SOURCE_ID_REQUIRED", 400)
            await erp.authorize()
        require_session(request, c.auth, c.settings)
        return {"items": rows, "capturedAt": iso(utcnow())}

    @router.get("/freight-rules")
    async def freight_rules(request: Request, storeId: str):
        scope = require_session(request, c.auth, c.settings)
        async with gateway(c, scope, storeId, False) as erp:
            rows = await erp.rows("freight-rules")
            await erp.authorize()
        require_session(request, c.auth, c.settings)
        return {"items": [{k: r.get(k) for k in ("id", "name", "billing_unit", "currency", "channel")} for r in rows]}

    @router.get("/freight-quote")
    async def quote(request: Request, storeId: str, ruleId: int = Query(gt=0),
                    quantity: int | None = Query(default=None, gt=0, le=2147483647),
                    weightKg: float | None = Query(default=None, gt=0, le=1000000000),
                    volumeCbm: float | None = Query(default=None, gt=0, le=1000000000)):
        scope = require_session(request, c.auth, c.settings)
        async with gateway(c, scope, storeId, False) as erp:
            rule = await erp.client._get("/api/v1/freight-rules/" + str(ruleId))
            unit = rule.get("billing_unit")
            key, value = {"PIECE": ("quantity", quantity), "KG": ("weight_kg", weightKg),
                          "CBM": ("volume_cbm", volumeCbm)}.get(unit, (None, None))
            if key is None or value is None:
                raise HubError("FORM_QUANTITY_INVALID", 400)
            result = await erp.client._get("/api/v1/freight-quote", {"rule_id": ruleId, key: value})
            await erp.authorize()
        require_session(request, c.auth, c.settings)
        return {"result": result, "capturedAt": iso(utcnow()), "notice": "ERP规则试算，不是承运商实时报价或实际费用"}

    @router.get("/logistics-directory")
    async def directory(request: Request, storeId: str, kind: str = "carrier"):
        scope = require_session(request, c.auth, c.settings)
        if kind not in {"carrier", "channel"}:
            raise HubError("FORM_SOURCE_DENIED", 400)
        async with gateway(c, scope, storeId, True) as erp:
            raw = unwrap(await erp.client._get("/api/v1/logistics-directory", {"kind": kind, "limit": 100, "offset": 0}))
            result = {"items": [{"name": x["name"]} for x in raw.get("items", []) if x.get("name")], "kind": kind}
            await erp.authorize()
        require_session(request, c.auth, c.settings)
        return {"result": result, "capturedAt": iso(utcnow()), "notice": "只读目录；ERP尚未提供独立维护接口"}

    @router.get("")
    def forms(request: Request, page: int = Query(default=1, ge=1),
              pageSize: int = Query(default=10, ge=1, le=100), state: str = Query(default="", max_length=24)):
        return c.business_forms.list(require_session(request, c.auth, c.settings), page, pageSize, state)

    @router.post("/extract")
    async def extract(body: ExtractFormBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await c.business_forms.create(scope, body, request.headers.get("Idempotency-Key", ""))
        require_session(request, c.auth, c.settings)
        return result

    @router.get("/{identifier}")
    def get(identifier: str, request: Request):
        return c.business_forms.get(require_session(request, c.auth, c.settings), identifier)

    @router.get("/{identifier}/documents/{index}")
    def document(identifier: str, index: int, request: Request):
        content, filename = c.business_forms.document(require_session(request, c.auth, c.settings), identifier, index)
        return Response(content, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote_filename(filename, safe="")})

    @router.put("/{identifier}")
    async def edit(identifier: str, body: EditFormBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await c.business_forms.edit(scope, identifier, body)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/{identifier}/reextract")
    async def reextract(identifier: str, body: FormDecisionBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await c.business_forms.reextract(scope, identifier, body)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/{identifier}/approve")
    def approve(identifier: str, body: FormDecisionBody, request: Request):
        return c.business_forms.approve(require_session(request, c.auth, c.settings, write=True), identifier, body)

    @router.post("/{identifier}/reject")
    def reject(identifier: str, body: FormDecisionBody, request: Request):
        return c.business_forms.reject(require_session(request, c.auth, c.settings, write=True), identifier, body)

    @router.post("/{identifier}/execute")
    async def execute(identifier: str, body: FormDecisionBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await c.business_form_executions.execute(scope, identifier, body.revision)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/{identifier}/reconcile")
    async def reconcile(identifier: str, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await c.business_form_executions.reconcile(scope, identifier)
        require_session(request, c.auth, c.settings)
        return result

    return router
