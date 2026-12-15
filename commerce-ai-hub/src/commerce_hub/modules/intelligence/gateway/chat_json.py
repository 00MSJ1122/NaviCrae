import asyncio
import json
from decimal import Decimal
from urllib.parse import urlsplit
import httpx
from commerce_hub.foundation.clock import canonical, digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.artifacts import ArtifactStore
from commerce_hub.modules.analysis.runtime.budget import money


class ReplayGateway:
    pricing_ref = "DEMO_REPLAY_ZERO_REAL_COST"

    def worst_cost(self, request):
        return Decimal("0")

    def review_reserve(self):
        return Decimal("0")

    def prepare_classifier(self, messages, max_tokens):
        return Decimal("0")

    async def classify_json(self, messages, max_output_tokens=384):
        return {
            "envelope": {"kind": "FINAL", "output": {"route": "UNKNOWN", "slots": {}, "score": 0.0}},
            "providerRequestId": "SIMULATED-CLASSIFIER",
            "usage": {"inputTokens": 0, "outputTokens": 0, "cachedInputTokens": 0},
            "knownCost": "0", "actualModel": "REPLAY", "simulation": True,
        }

    async def answer_documents(self, messages, max_output_tokens=1800):
        from commerce_hub.modules.assistant.document_answer import replay_answer
        return {"envelope": {"output": replay_answer(messages)}, "providerRequestId": "SIMULATED-DOCUMENT-ANSWER",
                "usage": {"inputTokens": 0, "outputTokens": 0, "cachedInputTokens": 0},
                "knownCost": "0", "actualModel": "REPLAY", "simulation": True}

    async def generate(self, request, binding):
        if request["outputSchemaRef"] == "ReviewDraft":
            output = {
                "kind": "REVIEW_DRAFT",
                "decision": "PASS",
                "issues": [],
                "summary": "模拟审校，仅证明回放流程，不代表真实AI质量。",
            }
        else:
            context = json.loads(
                next(m["content"] for m in reversed(request["messages"]) if m["role"] == "USER")
            )
            findings = []
            for index, e in enumerate(context.get("evidence", [])[:8]):
                quote = e["text"].split("。")[0][:500]
                findings.append(
                    {
                        "kind": "EVIDENCE",
                        "claimId": "source-" + str(index + 1),
                        "text": quote,
                        "evidenceIds": [e["evidenceId"]],
                    }
                )
            for index, m in enumerate(context.get("metrics", [])[:24]):
                if m["evidenceIds"] and (not request["promptRef"].startswith("finads/") or m["value"] is not None):
                    findings.append(
                        {
                            "kind": "METRIC",
                            "claimId": "metric-" + str(index + 1),
                            "metricRef": m["metricRef"],
                            "evidenceIds": m["evidenceIds"],
                            "renderStyle": "VALUE",
                        }
                    )
            output = {
                "kind": "DOMAIN_EXPLANATION",
                "summary": "演示回放：按已登记的合成资料整理内部参考。",
                "findings": findings,
                "hypotheses": [],
                "limitations": ["人工设计的回放响应，非真实模型质量结论。"],
                "comparisonRefs": [],
                "recommendationNotes": [],
            }
        return {
            "envelope": {"kind": "FINAL", "output": output},
            "providerRequestId": "SIMULATED-" + digest(output)[:16],
            "usage": {"inputTokens": 0, "outputTokens": 0, "cachedInputTokens": 0},
            "knownCost": "0",
        }


class ChatJsonGateway:
    def __init__(self, settings, client=None):
        self.settings, self.client = settings, client
        self.pricing_ref = settings.pricing_ref or "UNCONFIGURED"
        self.store = ArtifactStore(settings.artifact_root)
        self.fingerprint = digest(
            {
                "url": settings.model_base_url,
                "model": settings.model_id,
                "keyHash": digest(settings.model_api_key.get_secret_value().encode()),
                "contextCap": settings.model_context_token_cap,
                "maxOutput": settings.model_max_output_tokens,
                "inputPrice": str(settings.model_input_price),
                "outputPrice": str(settings.model_output_price),
                "pricingRef": settings.pricing_ref,
                "boundConfirmed": settings.model_bound_confirmed,
            }
        )
        self.receipt_path = "preflight/" + self.fingerprint + "/receipt.json"

    def _configuration(self):
        s = self.settings
        if s.provider_mode != "real-model" or s.model_status == "NOT_CONFIGURED":
            raise HubError("MODEL_NOT_CONFIGURED", 409)
        url = urlsplit(s.model_base_url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise HubError("MODEL_ENDPOINT_NOT_APPROVED", 409)

    def worst_cost(self, request):
        self._configuration()
        s = self.settings
        return Decimal(
            money(
                (
                    Decimal(s.model_context_token_cap) * s.model_input_price
                    + Decimal(request["maxOutputTokens"]) * s.model_output_price
                )
                / Decimal(1_000_000)
            )
        )

    def review_reserve(self):
        return self.worst_cost({"maxOutputTokens": 1200})

    def verified(self):
        try:
            data = json.loads(self.store.read_named(self.receipt_path))
            return data.get("fingerprint") == self.fingerprint and data.get("status") == "VERIFIED"
        except (FileNotFoundError, ValueError):
            return False

    def prepare(self, request):
        self._configuration()
        if not self.verified():
            raise HubError("MODEL_PREFLIGHT_REQUIRED", 409)
        self.validate_capacity(request["messages"], request["maxOutputTokens"])

    def validate_capacity(self, messages, max_tokens):
        s = self.settings
        # This upper bound is allowed only for the operator-confirmed provider/tokenizer/pricing contract.
        if (
            len(canonical(messages).encode()) + 128 * len(messages) + 1024 + max_tokens
            > s.model_context_token_cap
            or max_tokens > s.model_max_output_tokens
        ):
            raise HubError("MODEL_CONTEXT_LIMIT", 409)

    def _body(self, messages, max_tokens):
        s = self.settings
        return {
            "model": s.model_id,
            "messages": [{"role": m["role"].lower(), "content": m["content"]} for m in messages],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
            "response_format": {"type": "json_object"},
        }

    async def _send(self, messages, max_tokens):
        self._configuration()
        s = self.settings
        self.validate_capacity(messages, max_tokens)
        body = self._body(messages, max_tokens)
        timeout = httpx.Timeout(connect=3, write=5, pool=2, read=25)

        async def perform(client):
            async with client.stream(
                "POST",
                s.model_base_url.rstrip("/") + "/chat/completions",
                json=body,
                headers={"Authorization": "Bearer " + s.model_api_key.get_secret_value()},
                timeout=timeout,
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise HubError("MODEL_HTTP_ERROR", 409, httpStatus=response.status_code)
                parts = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > 2 * 1024 * 1024:
                        raise HubError("MODEL_RESPONSE_LIMIT", 409)
                    parts.append(chunk)
                try:
                    return json.loads(b"".join(parts))
                except (ValueError, UnicodeError):
                    raise HubError("MODEL_PROTOCOL_UNSUPPORTED", 409) from None

        async with asyncio.timeout(25):
            if self.client is not None:
                data = await perform(self.client)
            else:
                async with httpx.AsyncClient() as client:
                    data = await perform(client)
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if choice["finish_reason"] != "stop" or not isinstance(content, str) or not content.strip():
                output = {"_invalidModelOutput": True}
            else:
                try:
                    output = json.loads(content)
                except ValueError:
                    output = {"_invalidModelJson": content[:64000]}
                if not isinstance(output, dict):
                    output = {"_invalidModelOutput": True}
            raw = data.get("usage")
            if raw is None:
                raw = {}
            if not isinstance(raw, dict):
                raise HubError("MODEL_PROTOCOL_UNSUPPORTED", 409)
            inp, out = raw.get("prompt_tokens"), raw.get("completion_tokens")
            valid_usage = (
                type(inp) is int
                and type(out) is int
                and 0 <= inp <= s.model_context_token_cap
                and 0 <= out <= max_tokens
            )
            cached = raw.get("prompt_cache_hit_tokens", 0)
            if type(cached) is not int or not valid_usage or not 0 <= cached <= inp:
                cached = 0
            cached_price = (
                getattr(s, "model_cached_input_price", s.model_input_price)
                if raw.get("prompt_cache_hit_tokens") is not None
                else s.model_input_price
            )
            cost = (
                money(
                    (
                        Decimal(inp - cached) * s.model_input_price
                        + Decimal(cached) * cached_price
                        + Decimal(out) * s.model_output_price
                    )
                    / Decimal(1_000_000)
                )
                if valid_usage
                else None
            )
            usage = {
                "inputTokens": inp if valid_usage else None,
                "outputTokens": out if valid_usage else None,
                "cachedInputTokens": cached if valid_usage else None,
            }
            return {
                "envelope": {"kind": "FINAL", "output": output},
                "finishReason": str(choice.get("finish_reason", ""))[:32],
                "providerRequestId": str(data.get("id", ""))[:1024] or None,
                "usage": usage,
                "knownCost": cost,
                "requestedModel": s.model_id,
                "actualModel": str(data.get("model", ""))[:200] or None,
            }
        except (KeyError, IndexError, TypeError):
            raise HubError("MODEL_PROTOCOL_UNSUPPORTED", 409) from None

    async def preflight(self):
        self._configuration()
        if self.verified():
            return json.loads(self.store.read_named(self.receipt_path))
        request = [{"role": "SYSTEM", "content": 'Return only the JSON object {"ok":true}.'}]
        if self.worst_cost({"maxOutputTokens": 32}) > self.settings.cost_cap:
            raise HubError("PREFLIGHT_COST_CAP", 409)
        wire = await self._send(request, 32)
        probe_ref = self.store.put_named(
            "preflight/" + self.fingerprint + "/" + new_id() + "/response.json", canonical(wire).encode()
        )
        if wire["envelope"]["output"] != {"ok": True} or wire["knownCost"] is None:
            raise HubError("MODEL_CAPABILITY_UNSUPPORTED", 409)
        receipt = {
            "status": "VERIFIED",
            "fingerprint": self.fingerprint,
            "modelId": self.settings.model_id,
            "pricingRef": self.pricing_ref,
            "priceUnit": self.settings.billing_currency + "_PER_MILLION_TOKENS",
            "tokenAndBillingBound": "OPERATOR_CONFIRMED",
            "verifiedAt": iso(utcnow()),
            "preflightKnownCost": wire["knownCost"],
            "probeRef": probe_ref.path,
            "probeHash": probe_ref.content_hash,
            "scope": "JSON/usage probe plus explicit operator-confirmed pricing/capacity contract; not model quality acceptance",
        }
        self.store.put_named(self.receipt_path, canonical(receipt).encode())
        return receipt

    def prepare_classifier(self, messages, max_tokens):
        self.prepare({"messages": messages, "maxOutputTokens": max_tokens})
        s = self.settings
        if not s.model_bound_confirmed or s.billing_currency != "CNY":
            raise HubError("CLASSIFIER_PRICING_NOT_CONFIRMED", 409)
        # Same operator-confirmed byte/token upper bound used by validate_capacity.
        upper_input = len(canonical(messages).encode()) + 128 * len(messages) + 1024
        return ((Decimal(upper_input) * s.model_input_price + Decimal(max_tokens) * s.model_output_price)
                / Decimal(1_000_000)).quantize(Decimal("0.000001"), rounding="ROUND_CEILING")

    def classifier_model_verified(self, wire):
        return wire.get("actualModel") == self.settings.model_id

    async def classify_json(self, messages, max_output_tokens=384):
        self.prepare_classifier(messages, max_output_tokens)
        return await self._send(messages, max_output_tokens)

    async def answer_documents(self, messages, max_output_tokens=1800):
        self.prepare_classifier(messages, max_output_tokens)
        return await self._send(messages, max_output_tokens)

    async def generate(self, request, binding):
        self._configuration()
        if not self.verified():
            raise HubError("MODEL_PREFLIGHT_REQUIRED", 409)
        return await self._send(request["messages"], request["maxOutputTokens"])
