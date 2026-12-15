"""Shared read-only HTTP mechanics; domain routers select a fixed scenario."""
import json
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Request, Query
from fastapi.responses import Response, JSONResponse
from sqlalchemy import select, or_, and_
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.clock import iso, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AnalysisRun, AnalysisSnapshot
from commerce_hub.modules.integrations.performance_sources import analysis_request


def source_status(c, scope):
    from commerce_hub.modules.integrations.erp_connection import connection_id
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile
    stores, configured = [], False
    mode = c.settings.performance_source_mode
    zone = "UTC"
    if mode == "fixture":
        stores = [{"id": sid, "label": sid} for sid in scope.store_ids]
        configured = True
    else:
        try:
            p = load_operations_profile()
            if (p.get("actorId") == scope.actor_id and p.get("tenantId") == scope.tenant_id
                    and p.get("environment") == scope.environment and p.get("connectionId") == connection_id(c.settings)):
                stores = [{"id": s["localStoreId"], "label": s["platform"] + " · " + s["store_name"]}
                          for s in p["stores"] if s["localStoreId"] in scope.store_ids]
                zone = p["businessTimezone"]
                configured = bool(stores)
        except HubError:
            pass
    today = utcnow().replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone)).date()
    return {"sourceMode": mode, "datasetKind": "SYNTHETIC" if mode == "fixture" else "USER_MAINTAINED",
            "status": "CONFIGURED_NOT_VERIFIED" if configured else "SOURCE_NOT_CONFIGURED",
            "connectionId": connection_id(c.settings) if mode == "erp-readonly" else None,
            "stores": stores, "businessTimezone": zone, "currencyOptions": ["USD", "CNY"],
            "campaignOptions": {sid: [{"id": "1", "label": "合成 Campaign 1"}, {"id": "2", "label": "合成 Campaign 2"}] for sid in scope.store_ids} if mode == "fixture" else {},
            "attributionWindows": [7], "attributionStatus": "UNVERIFIED" if mode == "erp-readonly" else "SYNTHETIC",
            "defaultFrom": (today - timedelta(days=8)).isoformat(), "defaultTo": (today - timedelta(days=1)).isoformat(),
            "diagnosticsEnabled": c.settings.performance_diagnostics_enabled,
            "asOf": iso(utcnow()), "businessWrites": False, "providerMode": c.settings.provider_mode}


def build_performance_router(c):
    router = APIRouter(prefix="/api/v1/performance")
    @router.get("/source-status")
    def config(request: Request):
        return source_status(c, require_session(request, c.auth, c.settings))
    from pydantic import BaseModel, ConfigDict
    class DateQuery(BaseModel):
        model_config = ConfigDict(extra="forbid")
        storeId: str
        dateFrom: str
        dateTo: str
        currency: str
        businessTimezone: str
        compare: bool
        includeAdvertising: bool
        campaignId: str | None
        attributionWindowDays: int

    @router.post("/window-query")
    def windows(body: DateQuery, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        config = source_status(c, scope)
        if body.storeId not in {s["id"] for s in config["stores"]} or body.businessTimezone != config["businessTimezone"]:
            raise HubError("PERFORMANCE_STORE_DENIED", 403)
        from datetime import datetime, date, time
        try:
            zone = ZoneInfo(body.businessTimezone)
            start_day, end_day = date.fromisoformat(body.dateFrom), date.fromisoformat(body.dateTo)
            def stamp(day):
                return datetime.combine(day, time.min, zone).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            days = (end_day - start_day).days
            if not 1 <= days <= 31:
                raise ValueError()
        except (ValueError, KeyError):
            raise HubError("INVALID_BUSINESS_WINDOW", 400) from None
        return {"storeId": body.storeId, "currency": body.currency, "businessTimezone": body.businessTimezone,
                "window": {"from": stamp(start_day), "to": stamp(end_day)}, "asOf": iso(utcnow()),
                "comparisonWindow": {"from": stamp(start_day - timedelta(days=days)), "to": stamp(start_day)} if body.compare else None}
    return router


def business_router(c, prefix, scenario, capture_type, command_type):
    router = APIRouter(prefix="/api/v1/" + prefix, tags=[prefix])

    async def capture(body, request):
        scope = require_session(request, c.auth, c.settings, write=True)
        if body.storeId not in scope.store_ids:
            raise HubError("PERFORMANCE_STORE_DENIED", 403)
        query = body.model_dump(by_alias=True)
        if scenario == "ADS_OPERATIONS":
            meta = source_status(c, scope)
            if body.attributionWindowDays not in meta["attributionWindows"]:
                raise HubError("ATTRIBUTION_WINDOW_NOT_ENABLED", 400)
            if body.campaignId is not None:
                allowed = {x["id"] for x in meta["campaignOptions"].get(body.storeId, [])}
                if body.campaignId not in allowed:
                    raise HubError("CAMPAIGN_NOT_AUTHORIZED_OR_UNVERIFIED", 403)
        if c.settings.performance_source_mode == "fixture":
            # Fixture mode is explicit; never reached as a recovery from a live failure.
            from commerce_hub.modules.integrations.performance_fixture import capture_fixture
            return capture_fixture(c, scope, scenario, query)
        from commerce_hub.modules.integrations.adapters.data_platform.erp import capture as collect
        result = await collect(c, scope, scenario, query)
        require_session(request, c.auth, c.settings)
        return result
    capture.__annotations__ = {"body": capture_type, "request": Request}
    router.add_api_route("/captures", capture, methods=["POST"])

    async def create(body, request):
        scope = require_session(request, c.auth, c.settings, write=True)
        req = analysis_request(c, scope, scenario, body)
        result = c.analyses.create(scope, req, request.headers.get("Idempotency-Key", ""))
        return JSONResponse(result, status_code=202)
    create.__annotations__ = {"body": command_type, "request": Request}
    router.add_api_route("/analyses", create, methods=["POST"])

    def authorize(scope, aid):
        with c.db.uow() as session:
            row, manifest = c.analyses.authorize(session, scope, aid)
            if manifest["request"]["scenario"] != scenario:
                raise HubError("SCENARIO_MISMATCH", 409)
            return row, manifest

    @router.get("/analyses")
    def history(request: Request, cursor: str | None = None, limit: int = Query(default=20, ge=1, le=50)):
        scope = require_session(request, c.auth, c.settings)
        with c.db.uow() as session:
            q = select(AnalysisRun, AnalysisSnapshot).join(AnalysisSnapshot, AnalysisRun.snapshot_id == AnalysisSnapshot.id).where(
                AnalysisRun.actor_id == scope.actor_id, AnalysisRun.tenant_id == scope.tenant_id,
                AnalysisRun.environment == scope.environment,
                AnalysisSnapshot.manifest_json["request"]["scenario"].as_string() == scenario)
            if cursor:
                anchor = session.scalar(select(AnalysisRun).where(AnalysisRun.id == cursor,
                    AnalysisRun.actor_id == scope.actor_id, AnalysisRun.tenant_id == scope.tenant_id,
                    AnalysisRun.environment == scope.environment))
                if anchor is None:
                    raise HubError("HISTORY_CURSOR_INVALID", 400)
                q = q.where(or_(AnalysisRun.created_at < anchor.created_at,
                    and_(AnalysisRun.created_at == anchor.created_at, AnalysisRun.id < anchor.id)))
            items, last, scanned = [], None, 0
            for row, snap in session.execute(q.order_by(AnalysisRun.created_at.desc(), AnalysisRun.id.desc()).limit(200)):
                scanned += 1
                last = row.id
                if snap.manifest_json["request"]["scenario"] != scenario:
                    continue
                try:
                    c.analyses.authorize(session, scope, row.id)
                except HubError:
                    continue
                req = snap.manifest_json["request"]
                from commerce_hub.contracts.performance import execution_mode
                items.append({"analysisId": row.id, "scenario": scenario, "executionMode": execution_mode(req),
                    "asOf": req["asOf"], "state": row.state, "createdAt": iso(row.created_at),
                    "window": req["window"], "storeId": req["parameters"]["storeId"],
                    "questionKind": req["parameters"]["questionKind"]})
                if len(items) == limit:
                    break
            return {"items": items, "nextCursor": last if len(items) == limit or scanned == 200 else None}

    @router.get("/analyses/{aid}")
    def status(aid: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        authorize(scope, aid)
        return c.analyses.status(scope, aid)

    async def result_response(aid, request, download=False):
        scope = require_session(request, c.auth, c.settings)
        authorize(scope, aid)
        await c.origin.check(scope, aid)
        scope = require_session(request, c.auth, c.settings)
        view = c.analyses.result(scope, aid)
        row, _ = authorize(scope, aid)
        if not row.result_ref:
            raise HubError("RESULT_NOT_READY", 409)
        raw = c.store.read(__import__("commerce_hub.infrastructure.artifacts", fromlist=["ArtifactRef"]).ArtifactRef(row.result_ref, row.result_hash))
        if json.loads(raw) != view:
            raise HubError("RESULT_HASH_MISMATCH", 409)
        headers = {"ETag": '"' + row.result_hash + '"', "X-Result-Hash": row.result_hash}
        if download:
            headers["Content-Disposition"] = 'attachment; filename="' + prefix + '-' + aid + '.json"'
        return Response(content=raw, media_type="application/json", headers=headers)

    @router.get("/analyses/{aid}/result")
    async def result(aid: str, request: Request):
        return await result_response(aid, request)

    @router.get("/analyses/{aid}/export")
    async def export(aid: str, request: Request):
        return await result_response(aid, request, True)
    return router
