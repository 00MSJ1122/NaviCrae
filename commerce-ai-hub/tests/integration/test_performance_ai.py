import asyncio
import json
from copy import deepcopy
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.modules.intelligence.gateway.chat_json import ReplayGateway
from tests.integration.test_api_reports import client_for
from tests.integration.test_performance_mvp import query


class RecordingGateway(ReplayGateway):
    def __init__(self, reject=False, invalid_once=False):
        self.requests, self.reject, self.invalid_once = [], reject, invalid_once
        self.roles = set()

    async def generate(self, request, binding):
        self.requests.append(deepcopy(request))
        context = json.loads(next(m["content"] for m in reversed(request["messages"]) if m["role"] == "USER"))
        role = binding["binding"]["agentId"]
        if self.invalid_once and role not in self.roles:
            self.roles.add(role)
            return {"envelope": {"kind": "FINAL", "output": {}}, "providerRequestId": "SIMULATED", "usage": {"inputTokens": 0, "outputTokens": 0, "cachedInputTokens": 0}, "knownCost": "0"}
        wire = await super().generate(request, binding)
        if role != "A08":
            wire["envelope"]["output"]["findings"] = [{"kind": "METRIC", "claimId": "computed-fact",
                "metricRef": next(m["metricRef"] for m in context["metrics"] if m["value"] is not None),
                "evidenceIds": context["metrics"][0]["evidenceIds"], "renderStyle": "VALUE"}]
        elif self.reject:
            wire["envelope"]["output"] = {"kind": "REVIEW_DRAFT", "decision": "INSUFFICIENT", "issues": [], "summary": "候选缺少足够解释支持。"}
        return wire


@pytest.mark.parametrize("prefix,kind", [("finance", "CONTRIBUTION_DIAGNOSIS"), ("advertising", "FUNNEL_CHANGE")])
@pytest.mark.parametrize("repair", [False, True])
def test_diagnostic_main_and_a08_same_projection_bounded_sends(seeded, prefix, kind, repair):
    gateway = RecordingGateway(invalid_once=repair)
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture", "performance_diagnostics_enabled": True}), seeded.db, seeded.store, gateway)
    client = client_for(c)
    q = query(prefix == "finance")
    q["comparisonWindow"] = {"from": "2026-11-09T00:00:00Z", "to": "2026-11-10T00:00:00Z"}
    ref = client.post(f"/api/v1/{prefix}/captures", json=q).json()["captureRef"]
    made = client.post(f"/api/v1/{prefix}/analyses", json={"captureRef": ref, "questionKind": kind,
        "question": "请说明可信变化、限制和下一步核查顺序"}, headers={"Idempotency-Key": "diagnostic"})
    assert made.status_code == 202, made.text
    aid = made.json()["analysisId"]
    while asyncio.run(c.executor.execute()):
        pass
    view = client.get(f"/api/v1/{prefix}/analyses/{aid}/result").json()
    assert view["state"] == "DEGRADED" and view["stopReason"] == "DEMO_REPLAY", (view, gateway.requests)
    assert len(gateway.requests) == (4 if repair else 2)
    contexts = [json.loads(next(m["content"] for m in reversed(r["messages"]) if m["role"] == "USER")) for r in gateway.requests]
    assert len({x["factProjectionHash"] for x in contexts}) == 1
    assert all(r["cachePolicy"] == "NONE" for r in gateway.requests)
    assert view["answer"] is None and view["aiVerified"] is False
    assert view["usageSummary"]["logicalCalls"] == len(gateway.requests)
    assert client.get(f"/api/v1/{prefix}/analyses/{aid}/result").status_code == 200
    assert len(gateway.requests) == (4 if repair else 2)


def test_rejected_review_hides_candidate(seeded):
    gateway = RecordingGateway(reject=True)
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture", "performance_diagnostics_enabled": True}), seeded.db, seeded.store, gateway)
    client = client_for(c)
    q = query()
    q["comparisonWindow"] = {"from": "2026-11-09T00:00:00Z", "to": "2026-11-10T00:00:00Z"}
    ref = client.post("/api/v1/finance/captures", json=q).json()["captureRef"]
    aid = client.post("/api/v1/finance/analyses", json={"captureRef": ref, "questionKind": "CONTRIBUTION_DIAGNOSIS", "question": "核查费用变化"}, headers={"Idempotency-Key": "reject"}).json()["analysisId"]
    while asyncio.run(c.executor.execute()):
        pass
    view = client.get(f"/api/v1/finance/analyses/{aid}/result").json()
    assert view["state"] == "DEGRADED" and view["stopReason"] == "RULES_ONLY"
    assert view["answer"] is None and view["demoReplaySummary"] is None
    assert len(gateway.requests) == 2


def test_missing_model_diagnostic_degrades_without_send(seeded):
    from pydantic import SecretStr
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture", "performance_diagnostics_enabled": True,
        "provider_mode": "real-model", "billing_currency": "CNY", "model_api_key": SecretStr(""), "model_base_url": "", "model_id": ""}),
        seeded.db, seeded.store)
    client = client_for(c)
    q = query()
    q["comparisonWindow"] = {"from": "2026-11-09T00:00:00Z", "to": "2026-11-10T00:00:00Z"}
    ref = client.post("/api/v1/finance/captures", json=q).json()["captureRef"]
    aid = client.post("/api/v1/finance/analyses", json={"captureRef": ref, "questionKind": "CONTRIBUTION_DIAGNOSIS", "question": "核查费用变化"},
        headers={"Idempotency-Key": "no-key-diag"}).json()["analysisId"]
    while asyncio.run(c.executor.execute()):
        pass
    v = client.get(f"/api/v1/finance/analyses/{aid}/result").json()
    assert v["state"] == "DEGRADED" and v["stopReason"] == "RULES_ONLY"
    assert v["answer"] is None and v["usageSummary"]["realProviderSends"] == 0
    assert v["metrics"]
