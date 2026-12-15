import asyncio
import copy
import httpx
from commerce_hub.bootstrap.releases import validate_contract
from commerce_hub.foundation.clock import parse_time, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.analysis.runtime.call_ledger import CallLedger
from commerce_hub.modules.analysis.runtime.task_executor import TaskLease


class SemanticRunner:
    def __init__(self, db, store, settings, gateway, ledger=None):
        self.db, self.store, self.settings, self.gateway = db, store, settings, gateway
        self.ledger = ledger or CallLedger(db, store, settings)

    def _valid(self, request, envelope):
        try:
            validate_contract("ModelEnvelope", envelope)
            if envelope.get("kind") != "FINAL":
                return False
            validate_contract(request["outputSchemaRef"], envelope["output"])
            return True
        except HubError:
            return False

    async def _one(self, request, model_binding, lease):
        call = self.ledger.reserve(
            lease, request, model_binding["operationKey"], model_binding["taskType"], model_binding["ordinal"]
        )
        while True:
            call = self.ledger.fetch(lease, call["logicalCallId"])
            pending = None
            for attempt in call["attempts"]:
                recovered = self.ledger.recover(lease, call, attempt)
                if recovered is not None:
                    envelope = recovered["normalizedResponse"]
                    self.ledger.reconcile(
                        lease, call["logicalCallId"], attempt["attemptId"], self._valid(request, envelope)
                    )
                    return envelope
                if attempt["status"] == "SUCCEEDED" or attempt["settled"]:
                    raise HubError("VALIDATED_RESPONSE_MISSING", 409)
                if attempt["status"] == "SENT":
                    self.ledger.mark_uncertain(lease, call["logicalCallId"], attempt["attemptId"])
                    raise HubError("MODEL_NETWORK_UNCERTAIN", 409)
                elif attempt["status"] == "UNCERTAIN":
                    raise HubError("MODEL_NETWORK_UNCERTAIN", 409)
                elif attempt["status"] == "RESERVED":
                    pending = attempt
            try:
                prepare = getattr(self.gateway, "prepare", None)
                if prepare:
                    prepare(request)
                remaining = (parse_time(lease.binding["deadlineAt"]) - utcnow()).total_seconds()
                if remaining <= 0:
                    raise HubError("DEADLINE_EXCEEDED", 409)
            except HubError:
                if pending is not None:
                    self.ledger.cancel_unsent(lease, call["logicalCallId"], pending["attemptId"])
                raise
            if pending is None:
                performance = request["promptRef"].startswith("finads/")
                if len(call["attempts"]) >= (1 if performance else 2):
                    raise HubError("MODEL_NETWORK_UNCERTAIN", 409)
                pending = self.ledger.reserve_attempt(
                    lease,
                    call["logicalCallId"],
                    self.gateway.worst_cost(request),
                    self.gateway.pricing_ref,
                    (self.gateway.worst_cost({**request, "maxOutputTokens": min(2048, self.settings.model_max_output_tokens)}) * 2
                     if performance else self.gateway.review_reserve()),
                )
            self.ledger.mark_sent(lease, call["logicalCallId"], pending["attemptId"])
            remaining = (parse_time(lease.binding["deadlineAt"]) - utcnow()).total_seconds()
            try:
                async with asyncio.timeout(min(25, remaining)):
                    wire = await self.gateway.generate(request, model_binding)
            except (TimeoutError, httpx.TransportError):
                self.ledger.mark_uncertain(lease, call["logicalCallId"], pending["attemptId"])
                raise HubError("MODEL_NETWORK_UNCERTAIN", 409) from None
            except HubError:
                self.ledger.mark_uncertain(lease, call["logicalCallId"], pending["attemptId"])
                raise
            self.ledger.write_response(lease, call, pending, wire)
            envelope = wire["envelope"]
            self.ledger.reconcile(
                lease, call["logicalCallId"], pending["attemptId"], self._valid(request, envelope)
            )
            return envelope

    async def generate(self, request, model_binding):
        validate_contract("ModelRequest", request)
        validate_contract("ModelCallBinding", model_binding)
        b = model_binding["binding"]
        role = b["agentId"]
        from commerce_hub.bootstrap.profiles import role_spec
        spec = role_spec(role)
        expected = spec["outputSchemaRef"]
        if (
            request["mode"] != "DIRECT"
            or not expected
            or request["outputSchemaRef"] != expected
            or request["taskType"] != model_binding["taskType"]
            or model_binding["round"] != 0
        ):
            raise HubError("MODEL_ROLE_NOT_ENABLED", 400)
        lease = TaskLease(b, role, spec["taskType"])
        envelope = await self._one(request, model_binding, lease)
        if self._valid(request, envelope):
            return envelope
        repair = copy.deepcopy(request)
        repair["taskType"] = "SCHEMA_REPAIR"
        repair["promptRef"] = request["promptRef"] + "-repair"
        repair["messages"].append(
            {
                "role": "SYSTEM",
                "content": "Your previous output did not match the required JSON schema. Return only the required object; retain the same facts, evidence and constraints. Do not add authority or actions.",
            }
        )
        rebound = {
            **model_binding,
            "operationKey": model_binding["operationKey"] + ":schema-repair",
            "ordinal": model_binding["ordinal"] + 1,
            "taskType": "SCHEMA_REPAIR",
        }
        envelope = await self._one(repair, rebound, lease)
        if not self._valid(repair, envelope):
            raise HubError("SCHEMA_REPAIR_EXHAUSTED", 409)
        return envelope
