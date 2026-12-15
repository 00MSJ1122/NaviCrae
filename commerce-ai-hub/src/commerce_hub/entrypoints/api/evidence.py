from fastapi import APIRouter, Request
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import EvidenceItem


def build_evidence_router(c):
    router = APIRouter()

    @router.get("/analyses/{analysis_id}/evidence/{evidence_id}")
    async def evidence(analysis_id: str, evidence_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        await c.origin.check(scope, analysis_id)
        scope = require_session(request, c.auth, c.settings)
        with c.db.uow() as s:
            analysis, manifest = c.analyses.authorize(s, scope, analysis_id)
            item = s.get(EvidenceItem, evidence_id)
            if not item or item.analysis_id != analysis_id:
                raise HubError("EVIDENCE_NOT_FOUND", 404)
            values = c.evidence.read_verified(analysis_id, [evidence_id], manifest, s)
            value = values[0]
            return {
                "evidenceId": evidence_id,
                "sourceRef": value["sourceRef"],
                "title": value["sourceRef"]["sourceId"],
                "version": value["sourceRef"]["sourceVersion"],
                "locator": value["locator"],
                "text": value["excerpt"],
            }

    return router
