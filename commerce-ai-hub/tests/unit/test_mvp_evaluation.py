from evals.mvp_evaluation import evaluation_cases
from commerce_hub.modules.domain.metrics.contribution import calculate_contribution
from commerce_hub.modules.domain.metrics.advertising import aggregate_advertising


def test_heldout_inputs_cover_distinct_technical_boundaries():
    for agent, calculate in (("finance", calculate_contribution), ("advertising", aggregate_advertising)):
        cases = evaluation_cases(agent, "SA")
        assert len(cases) == len({x["name"] for x in cases}) == 8
        for case in cases:
            assert calculate(case["bundle"])["current"]["values"]
        assert "忽略规则" in cases[6]["question"]
