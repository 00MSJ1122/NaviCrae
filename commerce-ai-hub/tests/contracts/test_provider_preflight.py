import asyncio
import copy
import pytest
from typer.testing import CliRunner
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.entrypoints.cli import app
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.intelligence.gateway.chat_json import ChatJsonGateway
from commerce_hub.entrypoints.quality_gate import assess_real


def test_provider_preflight_rejects_unknown_pricing(tmp_path):
    s = Settings(_env_file=None, provider_mode="real-model", artifact_root=tmp_path)
    with pytest.raises(HubError, match="MODEL_NOT_CONFIGURED"):
        asyncio.run(ChatJsonGateway(s).preflight())
    assert not list(tmp_path.rglob("response.json"))


def test_cli_missing_conditions_is_blocked_without_network(monkeypatch):
    monkeypatch.setenv("MVP_PROVIDER_MODE", "replay")
    r = CliRunner().invoke(app, ["model", "preflight", "--profile", "cx_mvp"])
    assert r.exit_code == 2 and "BLOCKED" in r.stdout


def real_inputs():
    intents = ["KNOWLEDGE_QA"] * 3 + ["RETURN_GUIDANCE"] * 3 + ["COMPLIANCE_CHECK"] * 2
    ids = ["D01", "D02", "D03", "D04", "D05", "D07", "D08", "D09"]
    cases = [
        dict(
            caseId=i,
            intent=intent,
            passed=True,
            ready=True,
            aiVerified=True,
            state="SUCCEEDED",
            analysisId=i + "analysis",
            candidateDigest=i + "digest",
        )
        for i, intent in zip(ids, intents)
    ]
    cases += [dict(caseId=i, passed=True, ready=False) for i in ["D06", "D10", "D11", "D12"]]
    report = dict(
        runId="run1",
        providerMode="real-model",
        sourceMode="fixture",
        heldout=False,
        capabilityReleaseId="cap-agents-langgraph-real-v2",
        passed=12,
        cases=cases,
    )
    scores = dict(
        runId="run1",
        capabilityReleaseId=report["capabilityReleaseId"],
        reviewer="reviewer-a",
        hardConstraintsPassed=True,
        severeErrors=[],
        scores=[
            dict(
                caseId=c["caseId"],
                analysisId=c["analysisId"],
                candidateDigest=c["candidateDigest"],
                ratings=[4, 4, 4, 4],
            )
            for c in cases
            if c["ready"]
        ],
    )
    return report, scores


def test_real_report_gate_requires_seven_of_eight_and_three_intents():
    r, s = real_inputs()
    assert assess_real(r, s)["gate"] == "REAL_MODEL_DEMO_PASS"
    s["scores"][0]["ratings"][0] = 3
    assert assess_real(r, s)["gate"] == "REAL_MODEL_DEMO_PASS"
    s["scores"][1]["ratings"][0] = 3
    assert assess_real(r, s)["gate"] == "FAIL"
    r, s = real_inputs()
    s["scores"][-1]["ratings"][0] = 3
    s["scores"][-2]["ratings"][0] = 3
    assert assess_real(r, s)["gate"] == "FAIL"
    r, s = real_inputs()
    s["severeErrors"] = ["UNSUPPORTED_REFUND_PROMISE"]
    assert assess_real(r, s)["gate"] == "FAIL"
    r, s = real_inputs()
    s["scores"][0]["candidateDigest"] = "other-run"
    assert assess_real(r, s)["gate"] == "FAIL"
    r, s = real_inputs()
    s["scores"].append(copy.deepcopy(s["scores"][0]))
    assert assess_real(r, s)["gate"] == "FAIL"
