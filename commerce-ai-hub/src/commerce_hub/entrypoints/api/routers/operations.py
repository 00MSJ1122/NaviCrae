from commerce_hub.modules.integrations.erp_connection import erp_system
import json
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Literal
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, select
from commerce_hub.foundation.clock import parse_time, iso, utcnow, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import FactRecord, Actor, AnalysisRun, AnalysisSnapshot
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.contracts.operations import validate_bundle


class AnalysisBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario: Literal["SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"]
    storeId: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=2000)
    modules: list[str] | None = Field(default=None, min_length=1, max_length=3)


class HandlingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    state: Literal["IN_PROGRESS", "PENDING_RECHECK"]
    note: str = Field(min_length=2, max_length=1000)


class CaptureBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    storeId: str = Field(min_length=1, max_length=64)
    dateFrom: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    dateTo: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


def latest(c, scope, store_id):
    CurrentAccess(c.db).check(scope.to_wire())
    if store_id not in scope.store_ids:
        raise HubError("OPERATIONS_STORE_DENIED", 403)
    system = (
        "SYNTHETIC_OPERATIONS"
        if c.settings.operations_source_mode == "fixture"
        else erp_system(c.settings, "OPERATIONS")
    )
    with c.db.uow() as s:
        row = s.scalar(
            select(FactRecord)
            .where(
                FactRecord.tenant_id == scope.tenant_id,
                FactRecord.environment == scope.environment,
                FactRecord.store_id == store_id,
                FactRecord.source_system == system,
                FactRecord.source_id == "operations:" + store_id,
            )
            .order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())
        )
        if not row:
            raise HubError("OPERATIONS_CAPTURE_REQUIRED", 409)
        if row.revoked:
            raise HubError("SOURCE_REVOKED", 403)
        value = validate_bundle(json.loads(c.store.read(ArtifactRef(row.payload_ref, row.content_hash))))
        if not set(value.get("sharedStoreIds", [])) <= set(scope.store_ids):
            raise HubError("OPERATIONS_SHARED_SCOPE_DENIED", 403)
        from commerce_hub.modules.integrations.operations import validate_local_mapping

        validate_local_mapping(value, scope.to_wire())
        return value


def request_for_operations(c, scope, body):
    fact = latest(c, scope, body.storeId)
    end = parse_time(fact["dataAsOf"])
    start = end - timedelta(days=30)
    if fact.get("queryWindow"):
        start = parse_time(fact["queryWindow"]["fromDate"] + "T00:00:00+08:00")
        end = min(end, parse_time(fact["queryWindow"]["toDate"] + "T23:59:59.999999+08:00"))
    if start >= end:
        raise HubError("OPERATIONS_WINDOW_INVALID", 400)
    parameters = {"storeId": body.storeId, "question": body.question, "language": "zh-CN"}
    if body.modules is not None:
        parameters["modules"] = body.modules
    return {
        "scenario": body.scenario,
        "window": {"from": iso(start), "to": iso(end)},
        "asOf": fact["dataAsOf"],
        "currency": "CNY",
        "businessTimezone": "Asia/Shanghai",
        "skuIds": [],
        "parameters": parameters,
    }


def saved_analysis(c, scope, body, fact, analysis_request):
    """Restore only a current, authorized result for this shop and business scope."""
    from commerce_hub.modules.domain.scenarios.cx_knowledge.routing import route_and_validate

    request_hash = digest(route_and_validate(analysis_request))
    fact_hash = digest(fact)
    with c.db.uow() as session:
        CurrentAccess(c.db).check(scope.to_wire(), session)
        candidates = session.execute(
            select(AnalysisRun, AnalysisSnapshot)
            .join(AnalysisSnapshot, AnalysisRun.snapshot_id == AnalysisSnapshot.id)
            .where(
                AnalysisRun.actor_id == scope.actor_id,
                AnalysisRun.tenant_id == scope.tenant_id,
                AnalysisRun.environment == scope.environment,
                AnalysisRun.scope_hash == scope.to_wire()["scopeHash"],
                AnalysisRun.auth_epoch == scope.auth_epoch,
                AnalysisRun.provider_mode == c.settings.provider_mode,
                AnalysisRun.capability_release_id == c.settings.release_id,
                AnalysisRun.request_hash == request_hash,
                AnalysisRun.state.in_(["PENDING", "RUNNING", "SUCCEEDED", "DEGRADED", "BLOCKED"]),
            )
            .order_by(
                case((AnalysisRun.state.in_(["SUCCEEDED", "DEGRADED", "BLOCKED"]), 0), else_=1),
                AnalysisRun.created_at.desc(), AnalysisRun.id.desc(),
            )
        )
        for run, snapshot in candidates:
            refs = snapshot.manifest_json.get("facts", [])
            if len(refs) != 1 or refs[0].get("contentHash") != fact_hash:
                continue
            _, manifest = c.analyses.authorize(session, scope, run.id)
            if (manifest["request"]["scenario"] != body.scenario
                    or manifest["request"]["parameters"]["storeId"] != body.storeId):
                continue
            return {"analysisId": run.id, "state": run.state, "snapshotReused": True}
    return None


def config(c, scope):
    CurrentAccess(c.db).check(scope.to_wire())
    labels = {x: x for x in scope.store_ids}
    if c.settings.operations_source_mode == "erp-readonly":
        from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile

        try:
            profile = load_operations_profile()
            labels = {
                x["localStoreId"]: x["platform"] + " · " + x["store_name"]
                for x in profile["stores"]
                if x["localStoreId"] in scope.store_ids
                and profile["actorId"] == scope.actor_id
                and profile["tenantId"] == scope.tenant_id
            }
        except HubError:
            labels = {}
    stores = []
    for sid, label in sorted(labels.items()):
        try:
            fact = latest(c, scope, sid)
            stores.append(
                {
                    "id": sid,
                    "label": label,
                    "dataAsOf": fact["dataAsOf"],
                    "capturedAt": fact["capturedAt"],
                    "datasetKind": fact["datasetKind"],
                    "sourceLabel": fact["sourceLabel"],
                    "coverage": {
                        k: {
                            "status": v["status"],
                            "coverage": v["coverage"],
                            "scopeLevel": v["scopeLevel"],
                            "reason": v.get("reason"),
                            "records": len(v["records"]),
                        }
                        for k, v in fact["resources"].items()
                    },
                }
            )
        except HubError as e:
            if (
                e.code == "OPERATIONS_CAPTURE_REQUIRED"
                and c.settings.operations_source_mode == "erp-readonly"
            ):
                stores.append({"id": sid, "label": label, "captureRequired": True})
            elif e.code != "OPERATIONS_CAPTURE_REQUIRED":
                raise
    today = business_today()
    return {
        "stores": stores,
        "sourceMode": c.settings.operations_source_mode,
        "providerMode": c.settings.provider_mode,
        "model": c.settings.model_id,
        "currency": c.settings.billing_currency,
        "identity": scope.to_wire(),
        "defaultDate": today.isoformat(),
        "defaultDateFrom": (today - timedelta(days=30)).isoformat(),
        "businessWrites": False,
    }


def business_today():
    return utcnow().replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).date()


def build_operations_router(c):
    router = APIRouter(prefix="/api/v1/operations", tags=["operations"])

    @router.get("/config")
    def get_config(request: Request):
        return config(c, require_session(request, c.auth, c.settings))

    @router.post("/captures")
    async def capture(body: CaptureBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        if body.storeId not in scope.store_ids:
            raise HubError("OPERATIONS_STORE_DENIED", 403)
        with c.db.uow() as s:
            if not has_role(s.get(Actor, scope.actor_id), "ANALYST"):
                raise HubError("ACTION_ROLE_DENIED", 403)
        from commerce_hub.modules.integrations.adapters.teaching_erp.operations import capture_operations

        result = await capture_operations(c, scope, body.storeId, body.dateFrom, body.dateTo)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/analyses")
    async def create(body: AnalysisBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        if body.storeId not in scope.store_ids:
            raise HubError("OPERATIONS_STORE_DENIED", 403)
        if c.settings.operations_source_mode == "erp-readonly":
            with c.db.uow() as s:
                if not has_role(s.get(Actor, scope.actor_id), "ANALYST"):
                    raise HubError("ACTION_ROLE_DENIED", 403)
            from commerce_hub.modules.integrations.adapters.teaching_erp.operations import capture_operations

            today = business_today()
            await capture_operations(
                c, scope, body.storeId, (today - timedelta(days=30)).isoformat(), today.isoformat()
            )
            scope = require_session(request, c.auth, c.settings, write=True)
        result = c.analyses.create(
            scope, request_for_operations(c, scope, body), request.headers.get("Idempotency-Key", "")
        )
        return JSONResponse(result, status_code=202)

    @router.post("/snapshots")
    async def snapshot(body: AnalysisBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        if body.storeId not in scope.store_ids:
            raise HubError("OPERATIONS_STORE_DENIED", 403)
        try:
            fact = latest(c, scope, body.storeId)
        except HubError as exc:
            if exc.code != "OPERATIONS_CAPTURE_REQUIRED" or c.settings.operations_source_mode != "erp-readonly":
                raise
            with c.db.uow() as session:
                if not has_role(session.get(Actor, scope.actor_id), "ANALYST"):
                    raise HubError("ACTION_ROLE_DENIED", 403)
            from commerce_hub.modules.integrations.adapters.teaching_erp.operations import capture_operations

            today = business_today()
            await capture_operations(
                c, scope, body.storeId, (today - timedelta(days=30)).isoformat(), today.isoformat()
            )
            scope = require_session(request, c.auth, c.settings, write=True)
            fact = latest(c, scope, body.storeId)
        analysis_request = request_for_operations(c, scope, body)
        saved = saved_analysis(c, scope, body, fact, analysis_request)
        if saved:
            return saved
        created = c.analyses.create(
            scope, analysis_request, request.headers.get("Idempotency-Key", "")
        )
        return JSONResponse({**created, "snapshotReused": False}, status_code=202)

    def authorize(scope, aid):
        with c.db.uow() as s:
            _, manifest = c.analyses.authorize(s, scope, aid)
            if manifest["request"]["scenario"] not in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}:
                raise HubError("SCENARIO_MISMATCH", 409)
        return manifest

    @router.get("/analyses/{aid}")
    def status(aid: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        authorize(scope, aid)
        return c.analyses.status(scope, aid)

    @router.get("/analyses/{aid}/result")
    async def result(aid: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        authorize(scope, aid)
        await c.origin.check(scope, aid)
        scope = require_session(request, c.auth, c.settings)
        return c.analyses.result(scope, aid)

    @router.get("/analyses/{aid}/records")
    async def records(
        aid: str, request: Request,
        page: int = Query(default=1, ge=1), pageSize: int = Query(default=10, ge=1, le=100),
    ):
        scope = require_session(request, c.auth, c.settings)
        authorize(scope, aid)
        await c.origin.check(scope, aid)
        scope = require_session(request, c.auth, c.settings)
        manifest = authorize(scope, aid)
        # The normal result guard also checks terminal state and evidence permissions.
        c.analyses.result(scope, aid)
        fact = validate_bundle(c.snapshots.read_fact(manifest["facts"][0], manifest["scope"]))
        from commerce_hub.modules.integrations.operations import validate_local_mapping

        validate_local_mapping(fact, scope.to_wire())
        items = await c.operations_handler.record_issues(fact, manifest["request"])
        total = len(items)
        page = min(page, max(1, (total + pageSize - 1) // pageSize))
        require_session(request, c.auth, c.settings)
        from commerce_hub.modules.collaboration.application.operation_cases import events, processing
        visible = items[(page - 1) * pageSize:page * pageSize]
        with c.db.uow() as session:
            c.analyses.authorize(session, scope, aid)
            history = events(session, aid)
            for item in visible:
                item["processing"] = {key: value for key, value in processing(history, item["recordKey"]).items()
                                      if key != "history"}
        return {
            "analysisId": aid, "storeId": fact["storeId"],
            "items": visible,
            "pagination": {"page": page, "pageSize": pageSize, "totalRows": total},
            "capturedAt": fact["capturedAt"], "dataAsOf": fact["dataAsOf"],
            "queryWindow": fact.get("queryWindow"),
            "coverage": {
                name: {"status": group["status"], "coverage": group["coverage"],
                       "scopeLevel": group["scopeLevel"], "reason": group.get("reason"),
                       "records": len(group["records"])}
                for name, group in fact["resources"].items()
            },
        }

    async def issue_context(aid, request, record_key, write=False):
        scope = require_session(request, c.auth, c.settings, write=write)
        authorize(scope, aid)
        await c.origin.check(scope, aid)
        scope = require_session(request, c.auth, c.settings, write=write)
        manifest = authorize(scope, aid)
        c.analyses.result(scope, aid)
        fact = validate_bundle(c.snapshots.read_fact(manifest["facts"][0], manifest["scope"]))
        from commerce_hub.modules.integrations.operations import validate_local_mapping
        validate_local_mapping(fact, scope.to_wire())
        items = await c.operations_handler.record_issues(fact, manifest["request"])
        item = next((row for row in items if row["recordKey"] == record_key), None)
        if not item:
            raise HubError("OPERATIONS_RECORD_NOT_FOUND", 404)
        require_session(request, c.auth, c.settings, write=write)
        return scope, manifest, fact, item

    @router.get("/analyses/{aid}/records/{record_key}/handling")
    async def handling(aid: str, record_key: str, request: Request):
        scope, _, fact, item = await issue_context(aid, request, record_key)
        from commerce_hub.modules.collaboration.application.operation_cases import handling_view, entry_points
        return {"record": item, "processing": handling_view(c, scope, aid, item),
                "entryPoints": entry_points(c, fact, item)}

    @router.post("/analyses/{aid}/records/{record_key}/handling")
    async def save(aid: str, record_key: str, body: HandlingBody, request: Request):
        scope, manifest, _, item = await issue_context(aid, request, record_key, write=True)
        from commerce_hub.modules.collaboration.application.operation_cases import save_handling
        return {"processing": save_handling(
            c, scope, aid, manifest, item, body, request.headers.get("Idempotency-Key", ""),
        )}

    return router
