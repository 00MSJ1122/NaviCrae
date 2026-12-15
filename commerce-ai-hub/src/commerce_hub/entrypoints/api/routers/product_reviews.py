"""Customer-service review capture, product catalog and grounded reports."""

from datetime import timedelta
from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from commerce_hub.contracts.product_reviews import CaptureBody, AnalysisBody
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.entrypoints.api.routers.operations import business_today
from commerce_hub.foundation.clock import iso
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import has_role, is_workspace_admin
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.infrastructure.product_review_models import ProductReviewReport
from commerce_hub.modules.analysis.application.product_reviews import ProductReviewService, MAX_REVIEWS
from commerce_hub.modules.domain.product_reviews import CATEGORIES
from commerce_hub.modules.integrations.product_reviews import (
    capture_reviews, catalog, load_capture, profile_for, revalidate_source, capture_stores,
)


def build_product_review_router(c):
    router = APIRouter(prefix="/api/v1/product-reviews", tags=["product-reviews"])
    service = ProductReviewService(c)

    def analyst(scope):
        with c.db.uow() as session:
            actor = session.get(Actor, scope.actor_id)
            if not actor or not has_role(actor, "ANALYST"):
                raise HubError("ACTION_ROLE_DENIED", 403)

    @router.get("/config")
    def config(request: Request):
        scope = require_session(request, c.auth, c.settings)
        stores, unavailable = [], None
        try:
            profile = profile_for(c, scope)
            stores = [{"id": p["localStoreId"], "name": p["platform"] + " · " + p["store_name"]}
                      for p in profile.get("stores", []) if p["localStoreId"] in scope.store_ids]
        except HubError as error:
            unavailable = error.code
        today = business_today()
        return {
            "stores": stores, "unavailable": unavailable, "sourceMode": c.settings.operations_source_mode,
            "providerMode": c.settings.provider_mode, "maxReviews": MAX_REVIEWS,
            "defaultDateFrom": (today - timedelta(days=30)).isoformat(), "defaultDateTo": today.isoformat(),
            "grouping": "SPU", "defaultScope": "ALL_AUTHORIZED_STORES",
            "categories": [{"id": k, "label": v["label"]} for k, v in CATEGORIES.items()],
        }

    @router.post("/captures")
    async def capture(body: CaptureBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        analyst(scope)
        result = await capture_reviews(c, scope, body.storeIds if body.storeIds is not None else body.storeId,
                                       body.dateFrom, body.dateTo)
        require_session(request, c.auth, c.settings)
        return {k: v for k, v in result.items() if k not in {"reviews", "mappingHash"}} | {
            "products": catalog(result), "totalReviews": len(result["reviews"]),
        }

    @router.get("/snapshot")
    async def current_snapshot(request: Request):
        scope = require_session(request, c.auth, c.settings)
        profile = profile_for(c, scope)
        from commerce_hub.foundation.clock import digest
        from commerce_hub.infrastructure.mysql import FactRecord
        from commerce_hub.modules.integrations.erp_connection import erp_system

        stores = sorted(p["localStoreId"] for p in profile["stores"] if p["localStoreId"] in scope.store_ids)
        with c.db.uow() as session:
            row = session.scalar(select(FactRecord).where(
                FactRecord.tenant_id == scope.tenant_id, FactRecord.environment == scope.environment,
                FactRecord.source_system == erp_system(c.settings, "REVIEWS"),
                FactRecord.source_id == "reviews:" + digest(stores)[:24],
            ).order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc()))
            if row is None:
                return {"captureRequired": True}
            result = load_capture(c, scope, row.id, session)
        await revalidate_source(c, scope, result)
        require_session(request, c.auth, c.settings)
        return {k: v for k, v in result.items() if k not in {"reviews", "mappingHash"}} | {
            "products": catalog(result), "totalReviews": len(result["reviews"]),
        }

    @router.get("/captures/{capture_id}")
    async def capture_catalog(capture_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        result = load_capture(c, scope, capture_id)
        await revalidate_source(c, scope, result)
        require_session(request, c.auth, c.settings)
        return {k: v for k, v in result.items() if k not in {"reviews", "mappingHash"}} | {
            "products": catalog(result), "totalReviews": len(result["reviews"]),
        }

    @router.post("/analyses")
    async def analyze(body: AnalysisBody, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        analyst(scope)
        result = await service.analyze(scope, body, request.headers.get("Idempotency-Key", ""))
        require_session(request, c.auth, c.settings)
        return result

    @router.get("/analyses")
    async def history(request: Request, storeId: str | None = Query(default=None, min_length=1, max_length=64)):
        scope = require_session(request, c.auth, c.settings)
        if storeId is not None and storeId not in scope.store_ids:
            raise HubError("REVIEW_STORE_DENIED", 403)
        items, origins = [], {}
        with c.db.uow() as session:
            admin = is_workspace_admin(session.get(Actor, scope.actor_id))
            query = select(ProductReviewReport).where(
                ProductReviewReport.tenant_id == scope.tenant_id,
                ProductReviewReport.environment == scope.environment,
                ProductReviewReport.source_mode == c.settings.operations_source_mode,
                ProductReviewReport.provider_mode == c.settings.provider_mode,
                ProductReviewReport.result_ref.is_not(None),
            ).order_by(ProductReviewReport.created_at.desc()).limit(20)
            if not admin:
                query = query.where(ProductReviewReport.actor_id == scope.actor_id,
                    ProductReviewReport.authorization_epoch == scope.auth_epoch)
            rows = session.scalars(query)
            for row in rows:
                try:
                    service.authorize(session, scope, row.id)
                    capture = load_capture(c, scope, row.capture_id, session)
                except HubError:
                    continue
                if storeId is not None and storeId not in capture_stores(capture):
                    continue
                product = next((p for p in catalog(capture) if p["key"] == row.product_key), None)
                if product:
                    origins[tuple(capture_stores(capture))] = capture
                    items.append({"id": row.id, "productName": product["name"], "sku": product["sku"],
                                  "spu": product.get("spu"), "storeCount": product.get("storeCount", 1),
                                  "grouping": capture.get("grouping", "LEGACY_LISTING"),
                                  "state": row.state, "createdAt": iso(row.created_at)})
        for origin in origins.values():
            await revalidate_source(c, scope, origin)
        require_session(request, c.auth, c.settings)
        return {"items": items}

    @router.get("/analyses/{report_id}")
    async def result(report_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        value = await service.result(scope, report_id)
        require_session(request, c.auth, c.settings)
        return value

    return router
