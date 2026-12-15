from commerce_hub.modules.integrations.erp_connection import erp_system, dataset_kind, approved_profile
import json
from datetime import date, datetime, timedelta
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.paths import ROOT
from commerce_hub.foundation.clock import canonical, digest, parse_time, iso
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.mysql import FactRecord, AgentTask
from commerce_hub.contracts.replenishment_inputs import ManualInputBody
from .replenishment_display import display_context
from .replenishment_queue import ScanBody, scan, scan_configuration


class AnalysisBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skuId: str = Field(min_length=1, max_length=128)
    question: str = Field(default="请解释当前补货建议、依据与限制", min_length=1, max_length=2000)
    inventoryContext: dict | None = None


class ProcurementBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    supplierName: str | None = Field(default=None, min_length=1, max_length=256)
    warehouseName: str | None = Field(default=None, min_length=1, max_length=256)
    plannedArrival: date | None = None
    purchaseUser: str | None = Field(default=None, min_length=1, max_length=100)
    taxRate: str | None = Field(default=None, pattern=r'^\d+(\.\d+)?$')
    freight: str | None = Field(default=None, pattern=r'^\d+(\.\d+)?$')
    otherFee: str | None = Field(default=None, pattern=r'^\d+(\.\d+)?$')


class FollowupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)


def request_for(c, sku, question, asof=None):
    asof = asof or c.settings.demo_business_asof
    end = parse_time(asof)
    return {
        "scenario": "REPLENISHMENT",
        "window": {"from": iso(end - timedelta(days=30)), "to": iso(end)},
        "asOf": asof,
        "currency": "CNY",
        "businessTimezone": "UTC",
        "skuIds": [sku],
        "parameters": {
            "question": question,
            "language": "zh-CN",
            "horizonDays": 14,
            "safetyDays": 5,
            "baselineDays": 30,
            "groupBy": "SKU",
        },
    }


def catalog(c, scope):
    CurrentAccess(c.db).check(scope.to_wire())
    if scope.tenant_id != "DEMO_TA" or "SA" not in scope.store_ids:
        raise HubError("SKU_SCOPE_DENIED", 403)
    if c.settings.replenishment_source_mode == "fixture":
        raw = json.loads((ROOT / "fixtures/replenishment/skus.json").read_text("utf8"))
        return {
            "snapshotId": digest(raw)[:26],
            "asOf": raw["asOf"],
            "mode": "fixture",
            "providerMode": c.settings.provider_mode,
            "model": c.settings.model_id,
            "items": [
                {
                    "sku": x["sku"],
                    "warehouse": x.get("warehouse") or "未指定",
                    "available": x.get("available"),
                    "dailyDemand": x.get("dailyDemand"),
                }
                for x in raw["skus"]
            ],
        }
    from commerce_hub.infrastructure.artifacts import ArtifactRef

    with c.db.uow() as s:
        rows = list(
            s.scalars(
                select(FactRecord)
                .where(
                    FactRecord.tenant_id == scope.tenant_id,
                    FactRecord.environment == scope.environment,
                    FactRecord.store_id.in_(scope.store_ids),
                    FactRecord.source_system == erp_system(c.settings, "SKU"),
                    FactRecord.revoked.is_(False),
                )
                .order_by(FactRecord.observed_at.desc())
            )
        )
        seen = set()
        items = []
        asofs = []
        captured = []
        configured = {x.strip() for x in c.settings.rp_erp_skus.split(",") if x.strip()}
        for row in rows:
            if row.source_id in seen or row.source_id not in configured:
                continue
            seen.add(row.source_id)
            fact = json.loads(c.store.read(ArtifactRef(row.payload_ref, row.content_hash)))
            asofs.append(fact["dataAsOf"])
            captured.append(iso(row.observed_at))
            items.append(
                {
                    "sku": row.source_id,
                    "warehouse": fact.get("warehouse") or "未指定",
                    "available": fact.get("available"),
                    "dailyDemand": fact.get("dailyDemand"),
                }
            )
        return {
            "snapshotId": digest(items)[:26],
            "asOf": max(asofs) if asofs else None,
            "capturedAt": max(captured) if captured else None,
            "mode": "erp-readonly",
            "providerMode": c.settings.provider_mode,
            "model": c.settings.model_id,
            "items": items,
            "configuredCount": len(configured),
            "uncapturedSkus": sorted(configured - seen),
        }


def assert_replenishment(c, scope, aid, s):
    row, m = c.analyses.authorize(s, scope, aid)
    if m["request"]["scenario"] != "REPLENISHMENT":
        raise HubError("SCENARIO_MISMATCH", 409)
    return row, m


def analysis_view(c, scope, aid):
    status = c.analyses.status(scope, aid)
    with c.db.uow() as s:
        a, m = assert_replenishment(c, scope, aid, s)
        tasks = list(
            s.scalars(select(AgentTask).where(AgentTask.analysis_id == aid).order_by(AgentTask.created_at))
        )
        states = {"PENDING": "RUNNING", "RUNNING": "RUNNING"}
        views = [
            {
                "id": t.id,
                "analysisId": aid,
                "kind": t.task_type,
                "state": t.state,
                "stage": t.node_key,
                "error": None,
                "question": m["request"]["parameters"]["question"],
                "elapsedMs": None,
            }
            for t in tasks
        ]
        return {
            "id": aid,
            "status": states.get(a.state, a.state),
            "stage": next((t.node_key for t in tasks if t.state == "RUNNING"), None),
            "createdAt": iso(a.created_at),
            "skuId": next(iter(m["request"].get("skuIds", [])), None),
            "inventoryContext": m.get("inventoryContext"),
            "displayContext": display_context(c, scope, m, s),
            "sourceMode": m["sourceMode"],
            "snapshotId": a.snapshot_id,
            "businessAsOf": m["request"].get("asOf"),
            "capturedAt": m.get("capturedAt"),
            "task": views[0] if views else None,
            "tasks": views,
            "reportId": aid if a.result_ref else None,
            "providerMode": a.provider_mode,
            "usageSummary": status["usageSummary"],
        }


def report_view(c, scope, aid):
    view = c.analyses.result(scope, aid)
    if view["scenario"] != "REPLENISHMENT":
        raise HubError("SCENARIO_MISMATCH", 409)
    result = view["assessment"]
    if result:
        result = json.loads(canonical(result))
        result["model"] = {
            "provider": c.settings.model_id if view["providerMode"] == "real-model" else "replay",
            "degraded": not view["aiVerified"],
            "logicalCalls": view["usageSummary"]["logicalCalls"],
            "stopReason": view["stopReason"],
        }
        if result["view"] == "READY" and not view["aiVerified"]:
            result["view"] = "DEGRADED"
        result["review"] = {
            "status": "PASS" if view["aiVerified"] else "RULES_ONLY",
            "note": view["stopReason"],
        }
        result["claims"] = []
        if view["answer"]:
            byref = {m["metricRef"]: m for m in view["metrics"]}
            for claim in view["answer"]["findings"]:
                metric = byref.get(claim.get("metricRef"))
                text = claim.get("text") or (
                    (metric["metricCode"] + "：" + metric["value"] + " " + metric["unit"]) if metric else ""
                )
                result["claims"].append(
                    {
                        "text": text,
                        "kind": claim["kind"],
                        "metricCode": metric["metricCode"] if metric else None,
                        "evidenceIds": claim["evidenceIds"],
                    }
                )
        result["evidence"] = [
            {
                "id": e["evidenceId"],
                "source": "商品、店仓库存及采购参数：" + e["title"],
                "endpoint": "/analyses/" + aid + "/evidence/" + e["evidenceId"],
                "asOf": view["businessAsOf"],
                "hash": None,
                "note": "本次分析使用当时保存的商品、库存、销量和采购资料；各项结论的测算过程见上方补货分析。",
            }
            for e in view["evidenceRefs"]
        ]
    if result:
        from .replenishment_basis import rule_basis
        with c.db.uow() as s:
            _, manifest = assert_replenishment(c, scope, aid, s)
            context = manifest.get("inventoryContext")
        result["ruleBasis"] = rule_basis(result, result["evidence"],
                                        inventory_context=context, source_mode=view["sourceMode"])
    return {
        "analysisId": aid,
        "taskId": None,
        "state": view["state"],
        "result": result,
        "error": view["stopReason"],
        "providerMode": view["providerMode"],
        "aiVerified": view["aiVerified"],
        "sourceMode": view["sourceMode"],
        "usageSummary": view["usageSummary"],
        "trace": {
            "steps": [n["label"] for t in view["traceSummary"] for n in t.get("nodes", [])],
            "metricRuns": 1,
            "qualityRuns": 1,
            "erpCalls": 0,
            "logicalCalls": view["usageSummary"]["logicalCalls"],
            "modelStop": view["stopReason"],
            "elapsedMs": 0,
        },
    }


def build_replenishment_router(c):
    router = APIRouter(prefix="/api/v1/replenishment", tags=["replenishment"])

    @router.get("/scan/config")
    async def scan_config(request: Request):
        scope = require_session(request, c.auth, c.settings)
        result = await scan_configuration(c, scope)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/scan")
    async def scan_inventory(body: ScanBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await scan(c, scope, body)
        require_session(request, c.auth, c.settings)
        return result

    @router.get("/skus")
    def skus(request: Request):
        return catalog(c, require_session(request, c.auth, c.settings))

    @router.get("/health")
    def health(request: Request):
        require_session(request, c.auth, c.settings)
        return {
            "status": "UP",
            "provider": c.settings.model_id,
            "providerMode": c.settings.provider_mode,
            "currency": c.settings.billing_currency,
        }

    @router.get("/overview")
    async def overview(request: Request):
        from decimal import Decimal
        from types import SimpleNamespace
        from commerce_hub.contracts.common import SnapshotMode
        from commerce_hub.contracts.replenishment import AnalysisRequest
        from commerce_hub.modules.domain.replenishment_ports import SnapshotRef
        from commerce_hub.modules.domain.replenishment_snapshot import _to_snapshot
        from commerce_hub.modules.domain.scenarios.replenishment.calculator import ReplenishmentRules
        from commerce_hub.modules.domain.scenarios.replenishment.trace import Trace

        scope = require_session(request, c.auth, c.settings)
        info = catalog(c, scope)
        items = []
        total_amount = Decimal("0")
        if info["mode"] == "fixture":
            raw = json.loads((ROOT / "fixtures/replenishment/skus.json").read_text("utf8"))["skus"]
        else:
            from commerce_hub.infrastructure.artifacts import ArtifactRef

            with c.db.uow() as s:
                rows = list(
                    s.scalars(
                        select(FactRecord)
                        .where(
                            FactRecord.tenant_id == scope.tenant_id,
                            FactRecord.environment == scope.environment,
                            FactRecord.store_id.in_(scope.store_ids),
                            FactRecord.source_system == erp_system(c.settings, "SKU"),
                            FactRecord.revoked.is_(False),
                        )
                        .order_by(FactRecord.observed_at.desc())
                    )
                )
                seen = set()
                raw = []
                for row in rows:
                    if row.source_id not in seen:
                        seen.add(row.source_id)
                        raw.append(json.loads(c.store.read(ArtifactRef(row.payload_ref, row.content_hash))))
        for row in raw:
            snap = _to_snapshot(row)
            source = SimpleNamespace(
                bind=lambda: SnapshotRef(
                    info["snapshotId"],
                    digest(row),
                    datetime.fromisoformat((row.get("dataAsOf") or info["asOf"]).replace("Z", "+00:00")),
                    SnapshotMode.FIXTURE if info["mode"] == "fixture" else SnapshotMode.LIVE,
                    info["mode"],
                ),
                load=lambda sku: snap,
            )
            rules = ReplenishmentRules(source=source, runner=None, settings=SimpleNamespace(ERP_BASE_URL=""))
            result = await rules.evaluate(AnalysisRequest(skuId=snap.sku), Trace())
            if result.action.eligible and result.action.draftAmount is not None:
                total_amount += result.action.draftAmount
            items.append(
                {
                    "sku": snap.sku,
                    "warehouse": snap.warehouse,
                    "view": result.view,
                    "quantity": str(result.action.draftQuantity)
                    if result.action.draftQuantity is not None
                    else None,
                    "gaps": [g.code for g in result.gaps],
                }
            )
        require_session(request, c.auth, c.settings)
        return {
            "total": len(items),
            "ready": sum(x["view"] == "READY" for x in items),
            "qualityBlocked": sum(x["view"] == "QUALITY_BLOCKED" for x in items),
            "blocked": sum(x["view"] == "BLOCKED" for x in items),
            "degraded": 0,
            "needAction": sum(Decimal(str(x["quantity"] or "0")) > 0 and x["view"] == "READY" for x in items),
            "suggestedAmount": str(total_amount),
            "provider": c.settings.model_id or c.settings.provider_mode,
            "classifier": "rules",
            "asOf": info["asOf"],
            "items": items,
        }

    @router.post("/analyses")
    async def create(body: AnalysisBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        if body.inventoryContext:
            from commerce_hub.modules.integrations.inventory import load_bundles, verify_inventory_origin
            from commerce_hub.contracts.inventory import InventoryQuery

            context = body.inventoryContext
            required = {"storeId", "warehouseId", "sourceVersion", "dateFrom", "dateTo", "safetyDays"}
            if set(context) != required or not context.get("warehouseId"):
                raise HubError("INVENTORY_ATTRIBUTION_REQUIRED", 409)
            InventoryQuery(dateFrom=context["dateFrom"], dateTo=context["dateTo"], safetyDays=context["safetyDays"])
            values, _ = load_bundles(c, scope, [context["storeId"]], context["dateFrom"], context["dateTo"])
            await verify_inventory_origin(c, scope, values)
            require_session(request, c.auth, c.settings)
            req = request_for(c, body.skuId, body.question, values[0]["stockObservedAt"])
            req["parameters"]["inventoryContext"] = context
        else:
            if c.settings.replenishment_source_mode == "erp-readonly" and c.settings.operations_source_mode == "erp-readonly":
                raise HubError("INVENTORY_CONTEXT_REQUIRED", 409)
            info = catalog(c, scope)
            req = request_for(c, body.skuId, body.question, info["asOf"] if info["mode"] == "erp-readonly" else None)
        result = c.analyses.create(scope, req, request.headers.get("Idempotency-Key", ""))
        return JSONResponse(analysis_view(c, scope, result["analysisId"]), status_code=202)

    @router.get("/analyses/{aid}")
    def status(aid: str, request: Request):
        return analysis_view(c, require_session(request, c.auth, c.settings), aid)

    @router.get("/analyses/{aid}/report")
    async def report(aid: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        await c.origin.check(scope, aid)
        scope = require_session(request, c.auth, c.settings)
        return report_view(c, scope, aid)

    @router.post("/analyses/{aid}/followups")
    def followup(aid: str, body: FollowupBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        with c.db.uow() as s:
            _, manifest = assert_replenishment(c, scope, aid, s)
        req = json.loads(canonical(manifest["request"]))
        req["parameters"]["question"] = body.question
        result = c.analyses.create(scope, req, request.headers.get("Idempotency-Key", ""))
        return JSONResponse(analysis_view(c, scope, result["analysisId"]), status_code=202)

    @router.post("/analyses/{aid}/inputs")
    def complete_inputs(aid: str, body: ManualInputBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        with c.db.uow() as s:
            _, manifest = assert_replenishment(c, scope, aid, s)
            from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

            guard_current(c.snapshots, manifest, s)
        req = json.loads(canonical(manifest["request"]))
        if manifest.get("inventoryContext"):
            raise HubError("DATA_COMPLETION_CENTER_REQUIRED", 409)
        req["parameters"].update({
            "manualInputs": body.values.model_dump(mode="json", exclude_none=True),
            "manualInputReason": body.reason,
            "inputSourceVersion": manifest.get("sourceFacts", manifest["facts"])[0]["sourceVersion"],
        })
        result = c.analyses.create(scope, req, request.headers.get("Idempotency-Key", ""))
        from commerce_hub.foundation.clock import new_id
        from commerce_hub.infrastructure.mysql import AuditEvent

        with c.db.uow() as s:
            s.add(AuditEvent(
                id=new_id(), actor_id=scope.actor_id, analysis_id=result["analysisId"],
                event_type="REPLENISHMENT_INPUTS_COMPLETED", reason_code="MANUAL_CONFIRMATION",
                details_json={"previousAnalysisId": aid, "fields": list(req["parameters"]["manualInputs"])},
            ))
        return JSONResponse(analysis_view(c, scope, result["analysisId"]), status_code=202)

    @router.post("/analyses/{aid}/proposals")
    def propose(aid: str, request: Request, body: ProcurementBody | None = None):
        return c.proposals.create(
            require_session(request, c.auth, c.settings, write=True),
            aid,
            body.model_dump(mode="json", exclude_none=True) if body else {},
        )

    @router.get("/proposals/{pid}")
    def proposal(pid: str, request: Request):
        return c.proposals.get(require_session(request, c.auth, c.settings), pid)

    @router.post("/proposals/{pid}/approve")
    def approve(pid: str, request: Request):
        return c.proposals.approve(require_session(request, c.auth, c.settings, write=True), pid)

    @router.post("/proposals/{pid}/execute")
    async def execute(pid: str, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await c.executions.execute(scope, pid)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/proposals/{pid}/reconcile")
    async def reconcile(pid: str, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        return await c.executions.reconcile(scope, pid)

    return router
