import json
import pytest
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.bootstrap.releases import ContractRegistry, parse_scenario_input
from commerce_hub.foundation.errors import HubError


@pytest.fixture()
def registry():
    return ContractRegistry()


def test_base_twenty_and_cx_regressions(registry):
    base = json.loads((ROOT / "assets/contracts/base-examples.json").read_text(encoding="utf-8"))
    for case in base["valid"]:
        registry.validate(
            case["definition"],
            case["value"],
            {"contracts": "base-core", "runtime": "base-runtime", "tools": "tools"}[case["schema"]],
        )
    cx = json.loads((ROOT / "evals/cx_contract_cases.json").read_text(encoding="utf-8"))
    for case in cx["cases"]:
        parse_scenario_input(case["request"])
    for example in cx["validOutputExamples"]:
        registry.validate(example["definition"], example["value"])
    for invalid in cx["invalidSchemaExamples"]:
        with pytest.raises(HubError):
            registry.validate(invalid["definition"], invalid["value"])


def test_profile_role_ceiling_and_runtime(registry):
    assert registry.supports("A09", "CX_KNOWLEDGE", "DIRECT", "DOMAIN")
    assert registry.supports("A08", "CX_KNOWLEDGE", "DIRECT", "REVIEW")
    assert not registry.supports("A01", "CX_KNOWLEDGE", "DIRECT", "DOMAIN")
    assert not registry.supports("A09", "CX_KNOWLEDGE", "FC", "DOMAIN")
    runtime = json.loads((ROOT / "assets/contracts/initial-runtime.json").read_text(encoding="utf-8"))
    registry.validate(None, runtime, "cx-runtime")
    runtime["contractVersion"] = "1.1"
    with pytest.raises(HubError):
        registry.validate(None, runtime, "cx-runtime")


def test_extra_fields_other_scene_and_invalid_window_rejected():
    req = json.loads((ROOT / "evals/mvp_cases.json").read_text(encoding="utf-8"))["cases"][0]["request"]
    for changed in [
        {**req, "approved": True},
        {**req, "scenario": "VOC"},
        {**req, "window": {"from": req["window"]["to"], "to": req["window"]["from"]}},
    ]:
        with pytest.raises(HubError):
            parse_scenario_input(changed)
