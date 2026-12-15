from fastapi import APIRouter, Request
from commerce_hub.entrypoints.api.auth import require_session
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess


def build_knowledge_router(c):
    router = APIRouter()

    @router.post("/knowledge/search")
    async def search(body: dict, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        if set(body) - {"query", "limit"}:
            raise HubError("INVALID_KNOWLEDGE_QUERY")
        result = await c.external_knowledge.search(body.get("query"), body.get("limit", 5))
        scope = require_session(request, c.auth, c.settings, write=True)
        CurrentAccess(c.db).check(scope.to_wire())
        return result

    return router
