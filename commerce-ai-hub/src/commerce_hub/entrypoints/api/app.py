from commerce_hub.modules.integrations.erp_connection import erp_system
from commerce_hub.entrypoints.api.body_limit import BodySizeLimit, BodyTooLarge
from commerce_hub.modules.integrations.source_config import describe_source
from commerce_hub.entrypoints.api.knowledge import build_knowledge_router
import json
import re
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.auth import build_auth_router, error_response, require_session
from commerce_hub.entrypoints.api.analyses import build_analysis_router
from commerce_hub.entrypoints.api.evidence import build_evidence_router
from commerce_hub.entrypoints.api.health import build_health_router, capabilities
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord, KnowledgeDocument


def create_app(container=None):
    c = container or Container()
    @asynccontextmanager
    async def lifespan(app):
        from commerce_hub.entrypoints.workers.background import BackgroundService
        from commerce_hub.entrypoints.workers.analysis import serve

        refresh = BackgroundService("workspace-refresh", c.workspace_refresh.serve).start()
        worker = (BackgroundService("analysis-worker", lambda: serve(c.executor)).start()
                  if c.settings.embedded_analysis_worker else None)
        app.state.background_services = [refresh] + ([worker] if worker else [])
        try:
            yield
        finally:
            await refresh.close()
            if worker:
                await worker.close()

    app = FastAPI(title="远帆补货与客服Agent", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.container = c
    app.add_middleware(BodySizeLimit)
    webroot = ROOT / "src/commerce_hub/entrypoints/web"
    templates = Environment(
        loader=FileSystemLoader(webroot / "templates"), autoescape=select_autoescape(["html"])
    )
    app.mount("/static", StaticFiles(directory=webroot / "static"), name="static")

    def render_workspace(initial_panel):
        entry = None
        stylesheets = []
        manifest_path = webroot / "static/replenishment/.vite/manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            bundle = manifest.get("index.html", {})
            if bundle.get("file"):
                entry = "/static/replenishment/" + bundle["file"]
                stylesheets = ["/static/replenishment/" + name for name in bundle.get("css", [])]
        else:
            # Existing installs remain usable until their next frontend build.
            page = webroot / "static/replenishment/index.html"
            if page.is_file():
                html = page.read_text(encoding="utf-8")
                script = re.search(r'<script\b[^>]*\bsrc="([^"]+)"', html)
                entry = script.group(1) if script else None
                stylesheets = re.findall(r'<link\b[^>]*\bhref="([^"]+\.css)"', html)
        return templates.get_template("workbench.html").render(
            initial_panel=initial_panel,
            frontend_entry=entry,
            frontend_stylesheets=stylesheets,
            replenishment_source_mode=c.settings.replenishment_source_mode,
            inventory_context_required=str(
                c.settings.replenishment_source_mode == "erp-readonly"
                and c.settings.operations_source_mode == "erp-readonly"
            ).lower(),
        )

    @app.get("/")
    def index():
        return RedirectResponse("/workbench", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    def login_page():
        return templates.get_template("login.html").render()

    @app.get("/workbench/replenishment", response_class=HTMLResponse)
    def replenishment_workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("replenishment")

    @app.get("/workbench/finance", response_class=HTMLResponse)
    def finance_workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("finance")

    @app.get("/workbench/advertising", response_class=HTMLResponse)
    def advertising_workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("advertising")

    @app.get("/workbench/operations", response_class=HTMLResponse)
    def operations_workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("operations")

    @app.get("/workbench", response_class=HTMLResponse)
    def workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("overview")

    @app.get("/workbench/product-reviews", response_class=HTMLResponse)
    def product_reviews_workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("reviews")

    @app.get("/workbench/business-forms", response_class=HTMLResponse)
    def business_forms_workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("forms")

    @app.get("/workbench/knowledge", response_class=HTMLResponse)
    def knowledge_workbench(request: Request):
        try:
            require_session(request, c.auth, c.settings)
        except HubError:
            return RedirectResponse("/login", status_code=303)
        return render_workspace("knowledge")

    @app.exception_handler(BodyTooLarge)
    async def body_too_large(request, exc):
        return JSONResponse({"error": {"code": "REQUEST_SIZE_LIMIT"}}, status_code=400)

    @app.exception_handler(HubError)
    async def hub_error(request, exc):
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"error": {"code": "INVALID_REQUEST"}}, status_code=400)

    @app.middleware("http")
    async def boundaries(request, call_next):
        if request.method == "POST":
            try:
                if int(request.headers.get("content-length", "0")) > 1024 * 1024:
                    return JSONResponse({"error": {"code": "REQUEST_SIZE_LIMIT"}}, status_code=400)
            except ValueError:
                return JSONResponse({"error": {"code": "INVALID_LENGTH"}}, status_code=400)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    from commerce_hub.entrypoints.api.routers.replenishment import build_replenishment_router

    from commerce_hub.entrypoints.api.routers.operations import build_operations_router

    from commerce_hub.entrypoints.api.routers.inventory import build_inventory_router

    from commerce_hub.entrypoints.api.routers.assistant import build_assistant_router

    from commerce_hub.entrypoints.api.routers.workspace import build_workspace_router

    from commerce_hub.entrypoints.api.routers.product_reviews import build_product_review_router

    app.include_router(build_product_review_router(c))
    from commerce_hub.entrypoints.api.routers.performance_api import build_performance_router
    from commerce_hub.entrypoints.api.routers.finance import build_finance_router
    from commerce_hub.entrypoints.api.routers.advertising import build_advertising_router
    app.include_router(build_performance_router(c))
    app.include_router(build_finance_router(c))
    app.include_router(build_advertising_router(c))
    app.include_router(build_workspace_router(c))
    app.include_router(build_assistant_router(c))
    app.include_router(build_inventory_router(c))
    app.include_router(build_operations_router(c))
    app.include_router(build_replenishment_router(c))
    from commerce_hub.entrypoints.api.routers.business_forms import build_business_forms_router

    app.include_router(build_business_forms_router(c))
    app.include_router(build_auth_router(c.auth, c.settings))
    app.include_router(build_analysis_router(c))
    app.include_router(build_evidence_router(c))
    app.include_router(build_health_router(c))
    app.include_router(build_knowledge_router(c))

    @app.get("/demo/config")
    def demo_config(request: Request):
        scope = require_session(request, c.auth, c.settings)
        examples = json.loads((ROOT / "assets/demo/examples.json").read_text(encoding="utf-8"))["examples"]
        allowed = (
            [
                {"sampleId": e["sampleId"], "label": e["label"], "request": e["request"]}
                for e in examples
                if e["tenantId"] == scope.tenant_id
                and e["environment"] == scope.environment
                and set(e["storeIds"]) <= set(scope.store_ids)
            ]
            if c.settings.source_mode == "fixture"
            else []
        )
        with c.db.uow() as s:
            docs = list(
                s.scalars(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.tenant_id == scope.tenant_id,
                        KnowledgeDocument.environment == scope.environment,
                    )
                )
            )
            categories = sorted(
                {
                    category
                    for d in docs
                    if set(d.store_ids) & set(scope.store_ids)
                    for category in d.metadata_json.get("productCategories", [])
                }
            )
            system = "SYNTHETIC" if c.settings.source_mode == "fixture" else erp_system(c.settings)
            facts = list(
                s.scalars(
                    select(FactRecord).where(
                        FactRecord.tenant_id == scope.tenant_id,
                        FactRecord.environment == scope.environment,
                        FactRecord.store_id.in_(scope.store_ids),
                        FactRecord.source_system == system,
                        FactRecord.revoked.is_(False),
                    )
                )
            )
            orders = [{"sourceId": f.source_id} for f in sorted(facts, key=lambda f: f.source_id)]
        default_request = json.loads(json.dumps(examples[0]["request"]))
        default_request["parameters"]["question"] = ""
        source_info = describe_source(c, scope, facts, default_request)
        if c.settings.source_mode == "erp-readonly":
            categories = sorted({x["productCategory"] or "UNKNOWN" for x in source_info["captures"]})
            orders = [{"sourceId": x["sourceId"]} for x in source_info["captures"]]
        return {
            "requestDefaults": default_request,
            "categories": categories,
            "orders": orders,
            **capabilities(c),
            "identity": scope.to_wire(),
            "examples": allowed,
            "intents": ["KNOWLEDGE_QA", "RETURN_GUIDANCE", "COMPLIANCE_CHECK"],
            "businessAsOf": default_request["asOf"],
            **source_info,
            "externalKnowledge": c.external_knowledge.status,
            "assistantSourceMode": "erp-readonly" if "erp-readonly" in (
                c.settings.source_mode, c.settings.operations_source_mode
            ) else "fixture",
        }

    return app
