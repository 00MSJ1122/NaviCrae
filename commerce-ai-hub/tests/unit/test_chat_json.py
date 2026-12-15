import asyncio
import json
from decimal import Decimal
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.intelligence.gateway.chat_json import ChatJsonGateway, ReplayGateway

GOOD = {
    "kind": "DOMAIN_EXPLANATION",
    "summary": "grounded",
    "findings": [],
    "hypotheses": [],
    "limitations": [],
    "comparisonRefs": [],
    "recommendationNotes": [],
}


def test_missing_configuration_never_sends(tmp_path):
    gateway = ChatJsonGateway(Settings(_env_file=None, provider_mode="real-model", artifact_root=tmp_path))
    with pytest.raises(HubError, match="NOT_CONFIGURED"):
        asyncio.run(gateway.preflight())


def test_preflight_and_chat_protocol_are_normalized(tmp_path):
    settings = Settings(
        _env_file=None,
        provider_mode="real-model",
        artifact_root=tmp_path,
        model_base_url="https://synthetic-model.invalid/v1",
        model_id="synthetic-model",
        model_api_key="synthetic-test-key",
        model_context_token_cap=8192,
        model_input_price="1",
        model_output_price="2",
        pricing_ref="synthetic-price-v1",
        model_bound_confirmed=True,
    )
    seen = []

    def wire(request):
        body = json.loads(request.content)
        seen.append(body)
        assert body["response_format"] == {"type": "json_object"}
        assert body["stream"] is False and body["messages"][0]["role"] in ("system", "user")
        output = {"ok": True} if body["max_tokens"] == 32 else GOOD
        return httpx.Response(
            200,
            json={
                "id": "synthetic-wire-id",
                "choices": [{"message": {"content": json.dumps(output)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    gateway = ChatJsonGateway(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(wire)))
    assert asyncio.run(gateway.preflight())["status"] == "VERIFIED"
    req = {
        "taskType": "DOMAIN_EXPLAIN",
        "promptRef": "cx-v1",
        "outputSchemaRef": "DomainExplanation",
        "mode": "DIRECT",
        "messages": [{"role": "SYSTEM", "content": "grounded JSON"}, {"role": "USER", "content": "{}"}],
        "maxOutputTokens": 1600,
        "temperature": 0,
        "cachePolicy": "NONE",
    }
    result = asyncio.run(gateway.generate(req, {}))
    assert result["envelope"]["output"] == GOOD
    assert result["usage"]["inputTokens"] == 20
    assert Decimal(result["knownCost"]) == Decimal("0.000040")
    assert len(seen) == 2


def test_replay_is_explicit_and_never_returns_usage_as_real():
    gateway = ReplayGateway()
    req = {"outputSchemaRef": "ReviewDraft", "messages": [{"role": "USER", "content": "{}"}]}
    reply = asyncio.run(gateway.generate(req, {}))
    assert reply["envelope"]["output"]["kind"] == "REVIEW_DRAFT"
    assert reply["providerRequestId"].startswith("SIMULATED")
    assert gateway.worst_cost(req) == 0


def test_failed_preflight_probe_can_be_retried_with_same_config(tmp_path):
    calls = []

    def wire(request):
        calls.append(1)
        output = {"wrong": True} if len(calls) == 1 else {"ok": True}
        return httpx.Response(
            200,
            json={
                "id": "probe",
                "choices": [{"message": {"content": json.dumps(output)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    s = Settings(
        _env_file=None,
        provider_mode="real-model",
        artifact_root=tmp_path,
        model_base_url="https://synthetic-model.invalid/v1",
        model_id="synthetic-model",
        model_api_key="synthetic-test-key",
        model_context_token_cap=8192,
        model_input_price="1",
        model_output_price="2",
        pricing_ref="synthetic-price-v1",
        model_bound_confirmed=True,
    )
    gateway = ChatJsonGateway(s, client=httpx.AsyncClient(transport=httpx.MockTransport(wire)))
    with pytest.raises(HubError, match="CAPABILITY_UNSUPPORTED"):
        asyncio.run(gateway.preflight())
    assert asyncio.run(gateway.preflight())["status"] == "VERIFIED"


@pytest.mark.parametrize(
    "bad", [b"", {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": [1]}]
)
def test_malformed_upstream_is_a_protocol_error_not_worker_crash(tmp_path, bad, monkeypatch):
    s = Settings(
        _env_file=None,
        provider_mode="real-model",
        artifact_root=tmp_path,
        model_base_url="https://synthetic.invalid/v1",
        model_id="synthetic",
        model_api_key="test",
        model_context_token_cap=8192,
        model_input_price="1",
        model_output_price="2",
        pricing_ref="test",
        model_bound_confirmed=True,
    )

    def send(req):
        return httpx.Response(200, content=bad) if isinstance(bad, bytes) else httpx.Response(200, json=bad)

    g = ChatJsonGateway(s, client=httpx.AsyncClient(transport=httpx.MockTransport(send)))
    monkeypatch.setattr(g, "verified", lambda: True)
    with pytest.raises(HubError, match="MODEL_PROTOCOL_UNSUPPORTED"):
        asyncio.run(
            g.generate({"messages": [{"role": "USER", "content": "test JSON"}], "maxOutputTokens": 100}, {})
        )
