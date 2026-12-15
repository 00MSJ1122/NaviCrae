"""Authenticated internal employee assistant endpoints."""
from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from commerce_hub.contracts.assistant import AssistantSlots
from commerce_hub.contracts.assistant import AskRequest, AssistantResponse
from commerce_hub.entrypoints.api.auth import COOKIE, require_session
from commerce_hub.foundation.identity import token_hash


class CompanySearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)


def build_assistant_router(c):
    router = APIRouter(tags=['internal-assistant'])

    @router.post('/assistant/ask', response_model=AssistantResponse)
    async def ask(body: AskRequest, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        session_hash = token_hash(request.cookies.get(COOKIE, ''))
        response = await c.assistant.ask(scope, session_hash, request.headers.get('Idempotency-Key', ''), body)
        require_session(request, c.auth, c.settings, write=True)
        return response

    @router.post('/assistant/documents/search', response_model=AssistantResponse)
    async def company_search(body: CompanySearchRequest, request: Request):
        scope = require_session(request, c.auth, c.settings, write=True)
        result = await c.assistant.documents.query(scope, AssistantSlots(), body.question)
        require_session(request, c.auth, c.settings, write=True)
        return result

    @router.get('/assistant/conversations/{request_id}')
    async def conversation(request_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        session_hash = token_hash(request.cookies.get(COOKIE, ''))
        turns = c.assistant.repository.conversation(request_id, scope, session_hash)
        for turn in turns:
            response = AssistantResponse.model_validate(turn['response'])
            await c.assistant._revalidate(scope, response)
            turn['response'] = response.model_dump(by_alias=True)
        require_session(request, c.auth, c.settings)
        return {'turns': turns}

    @router.get('/assistant/orders/evidence/{evidence_id}')
    async def order_evidence(evidence_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        result = await c.assistant.orders.evidence(scope, evidence_id)
        require_session(request, c.auth, c.settings)
        return result

    @router.get('/assistant/documents/evidence/{evidence_id}')
    def document_evidence(evidence_id: str, request: Request):
        scope = require_session(request, c.auth, c.settings)
        result = c.assistant.document_reader.evidence(scope, evidence_id)
        require_session(request, c.auth, c.settings)
        return result

    return router
