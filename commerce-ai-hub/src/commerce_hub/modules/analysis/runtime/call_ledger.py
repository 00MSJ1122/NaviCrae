import copy
import json
from decimal import Decimal
from commerce_hub.foundation.clock import canonical, digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.analysis.runtime.runtime_store import RuntimeStore
from commerce_hub.modules.analysis.runtime.budget import money, reserve_cost


class CallLedger:
    def __init__(self, db, store, settings):
        self.db, self.store, self.settings = db, store, settings
        self.runtime = RuntimeStore(db, settings)

    def reserve(self, lease, request, operation_key, task_type, ordinal=1):
        b = lease.binding
        identity = {
            "analysisId": b["analysisId"],
            "taskId": b["taskId"],
            "planVersion": b["planVersion"],
            "operationKey": operation_key,
            "round": 0,
            "ordinal": ordinal,
            "release": b["capabilityReleaseId"],
        }
        lid = digest(identity)
        frozen = {
            "modelRequest": request,
            "providerMode": self.settings.provider_mode,
            "release": self.settings.release_id,
            "modelId": self.settings.model_id,
            "providerConfigHash": digest(
                {
                    "url": self.settings.model_base_url,
                    "pricingRef": self.settings.pricing_ref,
                    "inputPrice": str(self.settings.model_input_price),
                    "outputPrice": str(self.settings.model_output_price),
                    "contextCap": self.settings.model_context_token_cap,
                    "currency": self.settings.billing_currency,
                    "cachedInputPrice": str(self.settings.model_cached_input_price),
                }
            ),
        }
        request_hash = digest(frozen)
        artifact = self.store.put_immutable(canonical(frozen).encode())

        def change(rt, a, t):
            if lid in rt["callLedger"]:
                old = rt["callLedger"][lid]
                if old["requestHash"] != request_hash:
                    raise HubError("REQUEST_HASH_MISMATCH", 409)
                return copy.deepcopy(old)
            budget = rt["budget"]
            performance = request["promptRef"].startswith("finads/")
            suffix = 2 if performance and t.agent_id != "A08" else 1 if t.agent_id in {"A03", "A09"} else 0
            if budget["logicalUsed"] >= (4 if performance else 16) - suffix:
                raise HubError("LOGICAL_BUDGET_EXCEEDED", 409)
            if task_type == "SCHEMA_REPAIR":
                if t.checkpoint.get("schemaRepairUsed"):
                    raise HubError("SCHEMA_REPAIR_EXHAUSTED", 409)
                t.checkpoint = {**t.checkpoint, "schemaRepairUsed": True}
            budget["logicalUsed"] += 1
            if t.agent_id == "A08":
                budget["reservedRequiredSuffix"] = 0
            call = {
                "logicalCallId": lid,
                "taskId": t.id,
                "planVersion": t.plan_version,
                "operationKey": operation_key,
                "round": 0,
                "ordinal": ordinal,
                "requestHash": request_hash,
                "frozenRequestRef": artifact.path,
                "logicalReserved": True,
                "status": "RESERVED",
                "attempts": [],
                "validatedResponseRef": None,
                "validatedResponseHash": None,
                "createdAt": iso(utcnow()),
            }
            rt["callLedger"][lid] = call
            t.checkpoint = {**t.checkpoint, "phase": "AWAIT_MODEL", "callOrdinal": ordinal}
            return copy.deepcopy(call)

        return self.runtime.mutate(lease, change)

    def fetch(self, lease, lid):
        with self.runtime.locked(lease) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            return copy.deepcopy(locked[1].runtime_json["callLedger"][lid])

    def reserve_attempt(self, lease, lid, worst, pricing_ref, suffix_cost=Decimal("0")):
        worst = Decimal(money(worst))

        def change(rt, a, t):
            call = rt["callLedger"][lid]
            frozen = json.loads(self.store.read_named(call["frozenRequestRef"]))
            performance = frozen["modelRequest"]["promptRef"].startswith("finads/")
            if len(call["attempts"]) >= (1 if performance else 2):
                raise HubError("PHYSICAL_ATTEMPT_LIMIT", 409)
            suffix = 2 if performance and t.agent_id != "A08" else 1 if t.agent_id in {"A03", "A09"} else 0
            if rt["budget"]["physicalUsed"] >= (4 if performance else 16) - suffix:
                raise HubError("PHYSICAL_BUDGET_EXCEEDED", 409)
            reserve_cost(rt["budget"], worst, Decimal(suffix_cost) if suffix else Decimal("0"))
            rt["budget"]["physicalUsed"] += 1
            attempt = {
                "attemptId": new_id(),
                "ordinal": len(call["attempts"]) + 1,
                "requestHash": call["requestHash"],
                "providerRequestId": None,
                "status": "RESERVED",
                "reservedWorstCost": money(worst),
                "knownCost": None,
                "uncertainHold": "0",
                "pricingRef": pricing_ref,
                "responseRef": None,
                "responseHash": None,
                "usage": {"inputTokens": None, "outputTokens": None, "cachedInputTokens": None},
                "settlementKey": None,
                "settled": False,
                "sentAt": None,
                "endedAt": None,
            }
            call["attempts"].append(attempt)
            return copy.deepcopy(attempt)

        return self.runtime.mutate(lease, change)

    def mark_sent(self, lease, lid, attempt_id):
        def change(rt, a, t):
            call = rt["callLedger"][lid]
            attempt = next(x for x in call["attempts"] if x["attemptId"] == attempt_id)
            if attempt["status"] != "RESERVED":
                raise HubError("ATTEMPT_ALREADY_SENT", 409)
            attempt["status"] = "SENT"
            attempt["sentAt"] = iso(utcnow())
            call["status"] = "RUNNING"

        self.runtime.mutate(lease, change)

    def mark_uncertain(self, lease, lid, attempt_id):
        def change(rt, a, t):
            call = rt["callLedger"][lid]
            attempt = next(x for x in call["attempts"] if x["attemptId"] == attempt_id)
            if attempt["status"] in {"RESERVED", "SENT"}:
                amount = Decimal(attempt["reservedWorstCost"])
                rt["budget"]["reservedWorstCost"] = money(Decimal(rt["budget"]["reservedWorstCost"]) - amount)
                rt["budget"]["uncertainHold"] = money(Decimal(rt["budget"]["uncertainHold"]) + amount)
                attempt["status"] = "UNCERTAIN"
                attempt["uncertainHold"] = money(amount)
                call["status"] = "UNCERTAIN"

        with self.db.uow() as s:
            a, t, m = self.runtime.rows(s, lease.binding["taskId"], allow_revoked=True)
            rt = copy.deepcopy(a.runtime_json)
            call = rt["callLedger"][lid]
            if call["taskId"] != t.id or a.id != lease.binding["analysisId"]:
                raise HubError("ACCOUNTING_BINDING_MISMATCH", 409)
            change(rt, a, t)
            self.runtime.save_runtime(a, rt)

    def response_path(self, lease, lid, attempt_id):
        b = lease.binding
        return (
            "ai/"
            + b["scope"]["tenantId"]
            + "/"
            + b["analysisId"]
            + "/"
            + lid
            + "/"
            + attempt_id
            + "/response.json"
        )

    def write_response(self, lease, call, attempt, wire):
        record = {
            "logicalCallId": call["logicalCallId"],
            "attemptId": attempt["attemptId"],
            "requestHash": call["requestHash"],
            "providerMode": self.settings.provider_mode,
            "release": self.settings.release_id,
            "providerRequestId": wire.get("providerRequestId"),
            "usage": wire.get("usage"),
            "knownCost": wire.get("knownCost"),
            "currency": wire.get("currency", self.settings.billing_currency),
            "finishReason": wire.get("finishReason"),
            "requestedModel": wire.get("requestedModel"),
            "actualModel": wire.get("actualModel"),
            "normalizedResponse": wire["envelope"],
            "normalizedResponseHash": digest(wire["envelope"]),
        }
        return self.store.put_named(
            self.response_path(lease, call["logicalCallId"], attempt["attemptId"]), canonical(record).encode()
        )

    def recover(self, lease, call, attempt):
        path = self.response_path(lease, call["logicalCallId"], attempt["attemptId"])
        try:
            raw = self.store.read_named(path)
        except FileNotFoundError:
            return None
        try:
            record = json.loads(raw)
            if (
                record["logicalCallId"] != call["logicalCallId"]
                or record["attemptId"] != attempt["attemptId"]
                or record["requestHash"] != call["requestHash"]
                or record["providerMode"] != self.settings.provider_mode
                or record["release"] != self.settings.release_id
                or digest(record["normalizedResponse"]) != record["normalizedResponseHash"]
                or (attempt["responseHash"] and digest(raw) != attempt["responseHash"])
            ):
                raise ValueError("binding/hash")
            return record
        except (ValueError, KeyError, TypeError):
            raise HubError("RESPONSE_INTEGRITY_FAILURE", 409) from None

    def reconcile(self, lease, lid, attempt_id, valid):
        # Accounting may finish after the task/deadline; it never writes business state.
        with self.db.uow() as s:
            a, t, m = self.runtime.rows(s, lease.binding["taskId"], allow_revoked=True)
            rt = copy.deepcopy(a.runtime_json)
            call = rt["callLedger"][lid]
            attempt = next(x for x in call["attempts"] if x["attemptId"] == attempt_id)
            record = self.recover(lease, call, attempt)
            if record is None:
                raise HubError("RESPONSE_NOT_PUBLISHED", 409)
            if call["taskId"] != t.id or call["planVersion"] != lease.binding["planVersion"]:
                raise HubError("ACCOUNTING_BINDING_MISMATCH", 409)
            self._apply_settlement(rt, call, attempt, record, lease, valid)
            self.runtime.save_runtime(a, rt)
            return record["normalizedResponse"]

    def _apply_settlement(self, rt, call, attempt, record, lease, valid):
        if attempt["settled"]:
            return
        amount = Decimal(attempt["reservedWorstCost"])
        cost = record.get("knownCost")
        try:
            known = Decimal(cost) if cost is not None else None
        except (ValueError, TypeError, ArithmeticError):
            raise HubError("PRICING_BOUND_BREACH", 409) from None
        if known is not None and (not known.is_finite() or known < 0 or known > amount):
            raise HubError("PRICING_BOUND_BREACH", 409)
        bucket = "uncertainHold" if attempt["status"] == "UNCERTAIN" else "reservedWorstCost"
        rt["budget"][bucket] = money(Decimal(rt["budget"][bucket]) - amount)
        if known is None:
            rt["budget"]["uncertainHold"] = money(Decimal(rt["budget"]["uncertainHold"]) + amount)
            attempt["status"] = "UNCERTAIN"
            attempt["uncertainHold"] = money(amount)
        else:
            rt["budget"]["knownSpent"] = money(Decimal(rt["budget"]["knownSpent"]) + known)
            attempt.update(status="SUCCEEDED", knownCost=money(known), uncertainHold="0", settled=True)
        lid = call["logicalCallId"]
        aid = attempt["attemptId"]
        raw = self.store.read_named(self.response_path(lease, lid, aid))
        attempt.update(
            providerRequestId=record.get("providerRequestId"),
            responseRef=self.response_path(lease, lid, aid),
            responseHash=digest(raw),
            usage=record.get("usage")
            or {"inputTokens": None, "outputTokens": None, "cachedInputTokens": None},
            endedAt=iso(utcnow()),
            settlementKey="settle:" + lid + ":" + aid,
        )
        call["status"] = "VALIDATED" if valid else "FAILED"
        if valid:
            call["validatedResponseRef"] = attempt["responseRef"]
            call["validatedResponseHash"] = attempt["responseHash"]

    def _cancel_unsent(self, rt, attempt):
        if attempt["status"] != "RESERVED" or attempt["sentAt"]:
            return
        amount = Decimal(attempt["reservedWorstCost"])
        rt["budget"]["reservedWorstCost"] = money(Decimal(rt["budget"]["reservedWorstCost"]) - amount)
        attempt.update(
            status="FAILED_DEFINITE",
            knownCost="0",
            uncertainHold="0",
            settled=True,
            endedAt=iso(utcnow()),
            settlementKey="not-sent:" + attempt["attemptId"],
        )

    def cancel_unsent(self, lease, lid, attempt_id):
        def change(rt, a, t):
            attempt = next(p for p in rt["callLedger"][lid]["attempts"] if p["attemptId"] == attempt_id)
            self._cancel_unsent(rt, attempt)

        self.runtime.mutate(lease, change)

    def settle_stopped(self, s, a, manifest):
        # Called with analysis row locked; no source permission, model call or business state write.
        from commerce_hub.contracts.analysis import TaskLease

        rt = copy.deepcopy(a.runtime_json)
        before = canonical(rt)
        for call in rt["callLedger"].values():
            lease = TaskLease(
                {"analysisId": a.id, "taskId": call["taskId"], "scope": manifest["scope"]}, "A09", "DOMAIN"
            )
            for attempt in call["attempts"]:
                if attempt["settled"]:
                    continue
                try:
                    record = self.recover(lease, call, attempt)
                    if record is not None:
                        self._apply_settlement(rt, call, attempt, record, lease, False)
                        continue
                except HubError:
                    # Corrupt/bound-breaching receipts never publish and keep a conservative hold.
                    pass
                if attempt["status"] == "RESERVED":
                    self._cancel_unsent(rt, attempt)
                elif attempt["status"] == "SENT":
                    amount = Decimal(attempt["reservedWorstCost"])
                    rt["budget"]["reservedWorstCost"] = money(
                        Decimal(rt["budget"]["reservedWorstCost"]) - amount
                    )
                    rt["budget"]["uncertainHold"] = money(Decimal(rt["budget"]["uncertainHold"]) + amount)
                    attempt.update(status="UNCERTAIN", uncertainHold=money(amount))
                    call["status"] = "UNCERTAIN"
        if canonical(rt) != before:
            self.runtime.save_runtime(a, rt)
