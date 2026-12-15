"""Transactional assistant state. All returned records are detached dictionaries."""
import json
import secrets
from datetime import timedelta
from decimal import Decimal
from sqlalchemy import select, func
from commerce_hub.foundation.clock import canonical, digest, new_id
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.infrastructure.assistant_models import AssistantRequestRecord as Request, AssistantModelCallRecord as Call
from commerce_hub.infrastructure.assistant_models import AssistantDocumentCallRecord as DocumentCall
from commerce_hub.infrastructure.artifacts import ArtifactRef


def dto(row, owner=False):
    return {**{c.name: getattr(row, c.name) for c in row.__table__.columns}, "owner": owner}


def money(value):
    return format(Decimal(value).quantize(Decimal("0.000001")), "f")


class AssistantRepository:
    def __init__(self, db, store):
        self.db, self.store = db, store

    def _now(self, s):
        return s.scalar(select(func.utc_timestamp(6)))

    def _authorize(self, s, row, scope, session_hash):
        CurrentAccess(self.db).check(scope.to_wire(), s)
        if not row or (row.actor_id, row.tenant_id, row.environment, row.authorization_epoch, row.session_hash) != (
            scope.actor_id, scope.tenant_id, scope.environment, scope.auth_epoch, digest(session_hash.encode())
        ):
            raise HubError("ASSISTANT_REQUEST_DENIED", 403)

    def begin(self, scope, session_hash, key, request):
        if not key or len(key) > 128:
            raise HubError("IDEMPOTENCY_KEY_REQUIRED", 400)
        identity = digest([scope.actor_id, scope.tenant_id, scope.environment, session_hash])
        request = dict(request)
        if request.get("continuationToken"):
            request["continuationToken"] = "sha256:" + digest(request["continuationToken"].encode())
        request_hash = digest(request)
        artifact = self.store.put_immutable(canonical(request).encode())
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)  # actor lock serializes new keys/rate limits
            old = s.scalar(select(Request).where(Request.identity_key == identity, Request.key_hash == digest(key.encode())).with_for_update())
            if old:
                self._authorize(s, old, scope, session_hash)
                if old.request_hash != request_hash:
                    raise HubError("IDEMPOTENCY_CONFLICT", 409)
                return dto(old)
            now = self._now(s)
            count = s.scalar(select(func.count()).select_from(Request).where(Request.identity_key == identity, Request.created_at >= now - timedelta(minutes=1)))
            if count >= 10:
                raise HubError("ASSISTANT_RATE_LIMIT", 429)
            row = Request(
                id=new_id(), identity_key=identity, key_hash=digest(key.encode()), actor_id=scope.actor_id,
                tenant_id=scope.tenant_id, environment=scope.environment, authorization_epoch=scope.auth_epoch,
                session_hash=digest(session_hash.encode()), request_hash=request_hash, request_ref=artifact.path,
                state="PROCESSING", clarification_count=0, created_at=now, updated_at=now,
            )
            s.add(row)
            s.flush()
            return dto(row, True)

    def finish(self, request_id, scope, session_hash, response):
        response = json.loads(canonical(response))
        if response.get("clarification"):
            response["clarification"].pop("continuationToken", None)
        artifact = self.store.put_immutable(canonical(response).encode())
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)
            row = s.get(Request, request_id, with_for_update=True)
            self._authorize(s, row, scope, session_hash)
            if row.state == 'FAILED' and row.response_ref:
                raise HubError('ASSISTANT_REQUEST_FINALIZED', 409)
            row.response_ref, row.response_hash = artifact.path, artifact.content_hash
            row.state = response["status"]
            row.analysis_id = response.get("analysisId")

    def result(self, request_id, scope, session_hash):
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)
            row = s.get(Request, request_id, with_for_update=True)
            self._authorize(s, row, scope, session_hash)
            if not row.response_ref:
                return None
            result = json.loads(self.store.read(ArtifactRef(row.response_ref, row.response_hash)))
            if result.get("clarification"):
                if row.clarification_count or row.clarification_expires_at <= self._now(s):
                    result.update(status="NO_EVIDENCE", clarification=None, answer="本次澄清已使用或过期，请新建查询。")
                else:
                    # Plaintext tokens never persist. Retry rotates within the ORIGINAL expiry.
                    token = secrets.token_urlsafe(32)
                    row.clarification_hash = digest(token.encode())
                    result["clarification"]["continuationToken"] = token
            return result

    def conversation(self, request_id, scope, session_hash, limit=20):
        """Read a bounded server-owned chain; every turn belongs to this login and scope."""
        turns, seen = [], set()
        with self.db.uow() as s:
            while request_id and len(turns) < limit:
                if request_id in seen:
                    raise HubError('ASSISTANT_CONTEXT_INVALID', 409)
                seen.add(request_id)
                row = s.get(Request, request_id)
                self._authorize(s, row, scope, session_hash)
                if not row.response_ref:
                    raise HubError('ASSISTANT_REQUEST_PROCESSING', 409)
                original = self.read_request(dto(row))
                response = json.loads(self.store.read(ArtifactRef(row.response_ref, row.response_hash)))
                turns.append({'question': original['question'], 'response': response})
                request_id = original.get('previousRequestId')
        return list(reversed(turns))

    def recover_incomplete(self, request_id, scope, session_hash, simulation):
        """After a bounded five-minute processing lease, fail closed without resending."""
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)
            row = s.get(Request, request_id, with_for_update=True)
            self._authorize(s, row, scope, session_hash)
            if row.response_ref:
                return json.loads(self.store.read(ArtifactRef(row.response_ref, row.response_hash)))
            calls = [s.scalar(select(model).where(model.request_id == request_id).with_for_update())
                     for model in (Call, DocumentCall)]
            calls = [call for call in calls if call]
            cutoff = self._now(s) - timedelta(minutes=5)
            if row.updated_at > cutoff or any(call.created_at > cutoff for call in calls):
                raise HubError('ASSISTANT_REQUEST_PROCESSING', 409, retryAfterSeconds=5)
            usage = {'currency': 'CNY', 'realProviderSends': 0, 'knownCost': '0', 'uncertainCost': '0', 'simulation': simulation}
            for call in calls:
                if call.state == 'SENT':
                    call.state = 'UNKNOWN'
                    call.uncertain_cost, call.reserved_cost = call.reserved_cost, '0.000000'
                frozen = json.loads(self.store.read(ArtifactRef(call.request_ref, call.request_hash)))
                simulated = frozen.get('providerMode') == 'replay'
                usage.update(realProviderSends=usage['realProviderSends'] + int(not simulated),
                             simulation=simulated,
                             knownCost=money(Decimal(usage['knownCost']) + Decimal(call.known_cost)),
                             uncertainCost=money(Decimal(usage['uncertainCost']) + Decimal(call.uncertain_cost)))
            response = {'requestId': request_id, 'status': 'FAILED', 'route': 'UNKNOWN',
                        'answer': '原请求处理已中断；本次未重发模型请求，请重新发起查询。',
                        'limitations': ['INTERRUPTED_REQUEST_NO_AUTOMATIC_RESEND'], 'usage': usage}
            from commerce_hub.contracts.assistant import AssistantResponse
            response = AssistantResponse.model_validate(response).model_dump(by_alias=True)
            artifact = self.store.put_immutable(canonical(response).encode())
            row.response_ref, row.response_hash, row.state = artifact.path, artifact.content_hash, 'FAILED'
            return response

    def issue_clarification(self, request_id, scope, session_hash):
        token = secrets.token_urlsafe(32)
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)
            row = s.get(Request, request_id, with_for_update=True)
            self._authorize(s, row, scope, session_hash)
            if row.clarification_count or row.clarification_hash:
                raise HubError("CLARIFICATION_EXHAUSTED", 409)
            row.clarification_hash = digest(token.encode())
            row.clarification_expires_at = self._now(s) + timedelta(minutes=10)
            row.state = "NEEDS_INPUT"
        return token

    def consume_clarification(self, token, scope, session_hash, answer, expected_question=None):
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)
            row = s.scalar(select(Request).where(Request.clarification_hash == digest(token.encode())).with_for_update())
            self._authorize(s, row, scope, session_hash)
            if row.clarification_count or row.clarification_expires_at <= self._now(s):
                raise HubError("CLARIFICATION_EXHAUSTED", 409)
            if expected_question is not None:
                original = self.read_request(dto(row))
                if original["question"] != expected_question:
                    raise HubError("CLARIFICATION_QUESTION_MISMATCH", 409)
            artifact = self.store.put_immutable(answer.encode())
            row.clarification_count = 1
            row.clarification_ref = artifact.path
            row.clarification_answer_hash = artifact.content_hash
            row.state = "PROCESSING"
            return dto(row, True)

    def claim_model(self, request_id, frozen_request, worst_cost, model_id, pricing_ref):
        return self._claim(request_id, frozen_request, worst_cost, model_id, pricing_ref,
                           Call, Decimal("0.02"), "CLASSIFIER")

    def claim_answer(self, request_id, frozen_request, worst_cost, model_id, pricing_ref):
        return self._claim(request_id, frozen_request, worst_cost, model_id, pricing_ref,
                           DocumentCall, Decimal("0.20"), "DOCUMENT_ANSWER")

    def _claim(self, request_id, frozen_request, worst_cost, model_id, pricing_ref, model, cap, prefix):
        worst = Decimal(worst_cost)
        if not worst.is_finite() or worst < 0 or worst > cap:
            raise HubError(prefix + "_BUDGET_EXCEEDED", 409)
        artifact = self.store.put_immutable(canonical(frozen_request).encode())
        with self.db.uow() as s:
            # Consistent actor -> request -> call lock order with begin/finish.
            actor_id = s.scalar(select(Request.actor_id).where(Request.id == request_id))
            actor = s.get(Actor, actor_id, with_for_update=True)
            row = s.get(Request, request_id, with_for_update=True)
            if not row or not actor or not actor.enabled or actor.auth_epoch != row.authorization_epoch:
                raise HubError("ACCESS_REVOKED", 403)
            old = s.scalar(select(model).where(model.request_id == request_id).with_for_update())
            if old:
                if old.request_hash != artifact.content_hash:
                    raise HubError("REQUEST_HASH_MISMATCH", 409)
                if old.state == "SENT":
                    old.state = "UNKNOWN"
                    old.uncertain_cost, old.reserved_cost = old.reserved_cost, "0.000000"
                return dto(old)
            count = s.scalar(select(func.count()).select_from(model).join(Request, model.request_id == Request.id).where(
                Request.identity_key == row.identity_key, model.created_at >= self._now(s) - timedelta(minutes=1)))
            if count >= (10 if prefix == 'CLASSIFIER' and frozen_request.get('conversation') else 3):
                raise HubError(prefix + "_RATE_LIMIT", 429)
            call = model(
                id=new_id(), request_id=request_id, model_id=model_id, pricing_ref=pricing_ref,
                request_hash=artifact.content_hash, request_ref=artifact.path, state="SENT",
                reserved_cost=money(worst), known_cost="0.000000", uncertain_cost="0.000000",
                created_at=self._now(s),
            )
            s.add(call)
            s.flush()
            return dto(call, True)

    def mark_unknown(self, call_id, *, document=False):
        with self.db.uow() as s:
            row = s.get(DocumentCall if document else Call, call_id, with_for_update=True)
            if row.state == "SENT":
                row.state = "UNKNOWN"
                row.uncertain_cost, row.reserved_cost = row.reserved_cost, "0.000000"
            return dto(row)

    def settle_model(self, call_id, wire, *, document=False):
        # Persist response before changing accounting state; replay can read this immutable artifact.
        artifact = self.store.put_immutable(canonical(wire).encode())
        with self.db.uow() as s:
            row = s.get(DocumentCall if document else Call, call_id, with_for_update=True)
            if row.state == "SUCCEEDED":
                return dto(row)
            row.response_ref, row.response_hash = artifact.path, artifact.content_hash
            row.provider_request_id = wire.get("providerRequestId")
            usage, cost = wire.get("usage"), wire.get("knownCost")
            valid_usage = (
                isinstance(usage, dict)
                and all(type(usage.get(k)) is int and usage[k] >= 0 for k in ("inputTokens", "outputTokens", "cachedInputTokens"))
                and usage["cachedInputTokens"] <= usage["inputTokens"]
            )
            try:
                value = Decimal(cost) if cost is not None else Decimal("NaN")
            except Exception:
                value = Decimal("NaN")
            if not valid_usage or not value.is_finite() or value < 0:
                row.state = "UNKNOWN"
                row.uncertain_cost = money(Decimal(row.reserved_cost) + Decimal(row.uncertain_cost))
            else:
                row.state, row.known_cost, row.uncertain_cost = "SUCCEEDED", money(value), "0.000000"
            row.reserved_cost = "0.000000"
            return dto(row)

    def read_request(self, record):
        return json.loads(self.store.read(ArtifactRef(record["request_ref"], record["request_hash"])))
