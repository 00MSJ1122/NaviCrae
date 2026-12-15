import asyncio
import json
from decimal import Decimal
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.modules.intelligence.gateway.deepseek import DeepSeekGateway
from commerce_hub.foundation.errors import HubError


def configured(tmp_path):
    return Settings(
        provider_mode="real-model",
        model_base_url="https://stariver.top/v1",
        model_id="deepseek-v4-flash",
        model_api_key="synthetic-only",
        artifact_root=tmp_path,
        model_context_token_cap=64000,
        model_max_output_tokens=2048,
        model_input_price=Decimal("1.632"),
        model_output_price=Decimal("6.528"),
        pricing_ref="stariver-v4-flash-cny-user-2026-11-12",
        model_bound_confirmed=True,
        billing_currency="CNY",
        analysis_cost_cap=Decimal("0.50"),
    )


def test_deepseek_request_and_cny_usage(tmp_path):
    def respond(request):
        body = json.loads(request.content)
        assert body["model"] == "deepseek-v4-flash"
        assert body["thinking"] == {"type": "disabled"}
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "id": "req-synthetic",
                "model": "deepseek-v4-flash",
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 40},
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await DeepSeekGateway(configured(tmp_path), client)._send(
                [{"role": "SYSTEM", "content": "JSON"}], 32
            )

    value = asyncio.run(run())
    assert value["knownCost"] == "0.000230"
    assert value["usage"]["cachedInputTokens"] == 40
    assert value["currency"] == "CNY"
    assert value["actualModel"] == "deepseek-v4-flash"


def test_deepseek_does_not_allow_unrelated_route(tmp_path):
    settings = configured(tmp_path).model_copy(update={"model_base_url": "https://unrelated.invalid/v1"})
    with pytest.raises(HubError, match="MODEL_ROUTE_NOT_APPROVED"):
        DeepSeekGateway(settings)._configuration()


def test_unified_scene_configuration_is_explicit(tmp_path):
    settings = configured(tmp_path)
    from commerce_hub.bootstrap.profiles import scenario_profile

    assert {scenario_profile(scene)[0] for scene in settings.enabled_scenarios} == {"A03", "A09", "A06", "ADS_OPERATIONS"}
    assert settings.analysis_cost_cap == Decimal("0.50")


def test_deepseek_rejects_another_actual_model(tmp_path):
    async def run():
        def respond(request):
            return httpx.Response(
                200,
                json={
                    "id": "wrong",
                    "model": "unrelated-model",
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await DeepSeekGateway(configured(tmp_path), client)._send(
                [{"role": "SYSTEM", "content": "JSON"}], 32
            )

    with pytest.raises(HubError, match="MODEL_IDENTITY_UNVERIFIED"):
        asyncio.run(run())


def test_replenishment_model_schema_cannot_request_unsupported_hypotheses(tmp_path):
    from commerce_hub.modules.intelligence.context.assembler import ContextAssembler
    from jsonschema import Draft202012Validator

    schema = ContextAssembler(configured(tmp_path))._schema("DomainExplanation", role="A03")
    value = {
        "kind": "DOMAIN_EXPLANATION",
        "summary": "规则参考",
        "findings": [],
        "hypotheses": [
            {
                "statement": "可能存在问题",
                "evidenceIds": ["01M77XX0BWFDVAR8WXKF818X4S"],
                "missingSupport": ["未核实"],
            }
        ],
        "limitations": [],
        "comparisonRefs": [],
        "recommendationNotes": [],
    }
    assert list(Draft202012Validator(schema).iter_errors(value))
