from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text


def capabilities(c):
    model = c.settings.model_status
    if c.settings.provider_mode == "real-model" and c.gateway.verified():
        model = "PREFLIGHT_VERIFIED_NOT_QUALITY_ACCEPTED"
    return {
        "profile": "agents",
        "enabledScenarios": c.settings.enabled_scenarios,
        "orchestrator": "LangGraph",
        "modelId": c.settings.model_id,
        "billingCurrency": c.settings.billing_currency,
        "providerMode": c.settings.provider_mode,
        "sourceMode": c.settings.source_mode,
        "capabilityReleaseId": c.settings.release_id,
        "model": model,
        "milvus": "COMPANY_KNOWLEDGE_CONFIGURED" if c.settings.knowledge_retrieval_mode == 'HYBRID' else "NOT_ENABLED",
        "companyKnowledge": {
            "retrievalMode": c.settings.knowledge_retrieval_mode,
            "embeddingModel": c.settings.knowledge_embedding_model,
            "embeddingDimension": c.settings.knowledge_embedding_dimension,
            "indexStatus": "CHECK_DOCUMENTS_STATUS_CLI",
        },
        "neo4j": "NOT_ENABLED",
        "externalActions": [],
    }


def build_health_router(c):
    router = APIRouter()

    @router.get("/health/live")
    def live():
        return {"status": "UP"}

    @router.get("/health/ready")
    def ready():
        try:
            with c.db.uow() as s:
                s.execute(text("SELECT 1"))
            ref = c.store.put_immutable(b"private-artifact-readiness-probe")
            c.store.read(ref)
            return {"mysql": "READY", "privateArtifacts": "READY"}
        except Exception:
            return JSONResponse({"mysqlOrArtifacts": "NOT_READY"}, status_code=503)

    @router.get("/health/capabilities")
    def caps():
        return capabilities(c)

    return router
