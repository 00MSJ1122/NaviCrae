"""Read-only desktop overview using the same authorization as analysis detail."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.clock import iso, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import is_workspace_admin
from commerce_hub.infrastructure.mysql import Actor, AnalysisRun, AnalysisSnapshot, ReplenishmentProposal
from .replenishment_display import display_context


def build_workspace_router(c):
    router = APIRouter(prefix="/api/v1/workspace")

    @router.get("/snapshots")
    def snapshot_status(request: Request):
        scope = require_session(request, c.auth, c.settings)
        result = c.workspace_refresh.status(scope)
        require_session(request, c.auth, c.settings)
        return result

    @router.post("/snapshots/refresh")
    def refresh_snapshots(request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = c.workspace_refresh.request(scope)
        require_session(request, c.auth, c.settings)
        return JSONResponse(result, status_code=202)

    @router.get("/overview")
    def overview(request: Request):
        scope = require_session(request, c.auth, c.settings)
        items = []
        display_cache: dict = {}
        limit = 100
        with c.db.uow() as session:
            query = (
                select(AnalysisRun)
                .join(AnalysisSnapshot, AnalysisSnapshot.id == AnalysisRun.snapshot_id)
                .where(
                    AnalysisRun.tenant_id == scope.tenant_id,
                    AnalysisRun.environment == scope.environment,
                    AnalysisSnapshot.manifest_json["request"]["scenario"].as_string().in_(["REPLENISHMENT", "CONTRIBUTION", "ADS_OPERATIONS"]),
                )
                .order_by(AnalysisRun.created_at.desc(), AnalysisRun.id.desc())
                .limit(limit)
            )
            if not is_workspace_admin(session.get(Actor, scope.actor_id)):
                query = query.where(AnalysisRun.actor_id == scope.actor_id)
            runs = list(session.scalars(query))
            proposals = {
                row.analysis_id: row
                for row in session.scalars(select(ReplenishmentProposal).where(
                    ReplenishmentProposal.analysis_id.in_([run.id for run in runs]),
                    ReplenishmentProposal.tenant_id == scope.tenant_id,
                    ReplenishmentProposal.environment == scope.environment,
                    ReplenishmentProposal.store_id.in_(scope.store_ids),
                ))
            }
            for run in runs:
                try:
                    _, manifest = c.analyses.authorize(session, scope, run.id)
                except HubError:
                    # Revoked snapshots and obsolete source/model modes stay inaccessible.
                    continue
                req = manifest["request"]
                replenishment = req["scenario"] == "REPLENISHMENT"
                params = req.get("parameters", {})
                sku = next(iter(req.get("skuIds", [])), "")
                proposal = proposals.get(run.id) if replenishment else None
                status = proposal.state if proposal else run.state
                stores = sorted({f["storeId"] for f in manifest.get("facts", []) if f.get("storeId")})
                if replenishment:
                    display = display_context(c, scope, manifest, session, display_cache)
                    title = " · ".join(filter(None, [display.get("productName"), sku, "补货分析"]))
                else:
                    from commerce_hub.modules.integrations.performance_sources import read_capture
                    try:
                        read_capture(c, scope.to_wire(), params["captureRef"], req["scenario"], session)
                    except HubError:
                        continue
                    display = {"storeName": params["storeId"]}
                    label = "利润贡献" if req["scenario"] == "CONTRIBUTION" else "广告经营"
                    title = label + " · " + params["storeId"] + " · " + req["window"]["from"][:10]
                items.append({
                    "id": run.id,
                    "agent": {"REPLENISHMENT": "replenishment", "CONTRIBUTION": "finance", "ADS_OPERATIONS": "advertising"}[req["scenario"]],
                    "title": title[:200],
                    "objectId": sku if replenishment else params["storeId"],
                    "storeIds": stores,
                    "storeNames": {sid: display.get("storeName") or "当前授权店铺" for sid in stores},
                    "warehouseName": display.get("warehouseName"),
                    "state": status,
                    "analysisState": run.state,
                    "proposalId": proposal.id if proposal else None,
                    "createdAt": iso(run.created_at),
                    "updatedAt": iso(run.updated_at),
                    "sourceMode": manifest["sourceMode"],
                    "providerMode": run.provider_mode,
                })
        # Revalidate the session after reading, including authorization-epoch changes.
        require_session(request, c.auth, c.settings)
        return {
            "items": items,
            "limit": limit,
            "updatedAt": iso(utcnow()),
            "metrics": {
                "replenishment": sum(x["agent"] == "replenishment" for x in items),
                "support": sum(x["agent"] == "support" for x in items),
                "finance": sum(x["agent"] == "finance" for x in items),
                "advertising": sum(x["agent"] == "advertising" for x in items),
                "running": sum(x["analysisState"] in {"PENDING", "RUNNING"} for x in items),
                "pending": sum(x["state"] == "PENDING_APPROVAL" for x in items),
                "attention": sum(x["analysisState"] in {"BLOCKED", "FAILED", "DEGRADED"} for x in items),
                "completed": sum(x["analysisState"] == "SUCCEEDED" for x in items),
            },
        }

    return router
