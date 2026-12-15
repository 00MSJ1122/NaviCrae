from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.domain.scenarios.cx_knowledge.routing import route_and_validate


def build_analysis_router(c):
    router = APIRouter()

    def expected_scene(scope, aid):
        with c.db.uow() as s:
            _, manifest = c.analyses.authorize(s, scope, aid)
            if manifest["request"]["scenario"] != "CX_KNOWLEDGE":
                raise HubError("SCENARIO_MISMATCH", 409)

    @router.post("/analyses")
    def create(body: dict, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        body = route_and_validate(body)
        if body["scenario"] != "CX_KNOWLEDGE":
            raise HubError("SCENARIO_MISMATCH", 409)
        result = c.analyses.create(scope, body, request.headers.get("Idempotency-Key", ""))
        return JSONResponse(result, status_code=202)

    @router.get("/analyses/{analysis_id}")
    def status(analysis_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        expected_scene(scope, analysis_id)
        result = c.analyses.status(scope, analysis_id)
        with c.db.uow() as session:
            _, manifest = c.analyses.authorize(session, scope, analysis_id)
            result["question"] = manifest["request"]["parameters"].get("question")
        return result

    @router.get("/analyses/{analysis_id}/result")
    async def result(analysis_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        expected_scene(scope, analysis_id)
        await c.origin.check(scope, analysis_id)
        scope = require_session(request, c.auth, c.settings)
        view = c.analyses.result(scope, analysis_id)
        etag = '"' + digest(view) + '"'
        if request.headers.get("If-None-Match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        return JSONResponse(view, headers={"ETag": etag})

    @router.post("/proposals")
    def reject_proposal(request: Request):
        require_session(request, c.auth, c.settings, write=True)
        raise HubError("ACTION_NOT_ALLOWED", 422)

    return router
