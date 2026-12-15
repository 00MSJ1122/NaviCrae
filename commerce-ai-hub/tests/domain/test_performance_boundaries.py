from copy import deepcopy
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from commerce_hub.contracts.performance import FinanceCaptureQuery
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.domain.prepared import initial, complete, validate_stage, contract_set_hash
from commerce_hub.modules.domain.scenarios.contribution.handler import ContributionHandler
from commerce_hub.modules.domain.scenarios.performance_validation import validate_explanation
from performance_samples import query


def test_query_requires_aware_complete_adjacent_bounded_days():
    FinanceCaptureQuery.model_validate(query())
    for changes in [{"asOf": "2026-11-20T00:00:00"}, {"window": {"from": "2026-11-10T01:00:00Z", "to": "2026-11-11T00:00:00Z"}},
                    {"comparisonWindow": {"from": "2026-11-07T00:00:00Z", "to": "2026-11-09T00:00:00Z"}}, {"actorId": "fake"}]:
        with pytest.raises(ValidationError):
            FinanceCaptureQuery.model_validate({**query(), **changes})


def test_stage_rejects_early_ready_order_and_changed_binding():
    request = {"scenario": "CONTRIBUTION", "parameters": {"questionKind": "FIN_REPORT"}}
    ctx = SimpleNamespace(manifest={"contractSetHash": contract_set_hash(), "request": request, "scope": {"scopeHash": "a" * 64}, "facts": []}, binding={
        "snapshotRef": {"snapshotId": "test", "manifestHash": "b" * 64}, "capabilityReleaseId": "test"})
    previous = initial(ctx)
    value = complete(previous, "observe_finance")
    value["result"] = {"dataStatus": "READY"}
    with pytest.raises(HubError, match="STAGE_RESULT_NOT_ALLOWED"):
        validate_stage(ctx, ContributionHandler(), previous, value, "observe_finance")
    value = complete(previous, "calculate_contribution")
    with pytest.raises(HubError, match="STAGE_ORDER_INVALID"):
        validate_stage(ctx, ContributionHandler(), previous, value, "calculate_contribution")
    value = complete(previous, "observe_finance")
    value["binding"]["scopeHash"] = "c" * 64
    with pytest.raises(HubError, match="PREPARED_BINDING_MISMATCH"):
        validate_stage(ctx, ContributionHandler(), previous, value, "observe_finance")


def test_grounding_rejects_free_numbers_and_unknown_refs():
    e = {"kind": "DOMAIN_EXPLANATION", "summary": "需要先核对费用。", "findings": [{"kind": "METRIC",
        "claimId": "fact", "metricRef": "m", "evidenceIds": ["01J00000000000000000000000"], "renderStyle": "VALUE"}],
        "hypotheses": [], "limitations": [], "comparisonRefs": [], "recommendationNotes": []}
    metrics = [{"metricRef": "m", "value": "50", "evidenceIds": ["01J00000000000000000000000"]}]
    evidence = [{"evidenceId": "01J00000000000000000000000", "excerpt": "原始来源"}]
    validate_explanation(e, metrics, evidence)
    for change in [lambda x: x.update(summary="利润50元"), lambda x: x["findings"][0].update(metricRef="foreign")]:
        bad = deepcopy(e)
        change(bad)
        with pytest.raises(HubError):
            validate_explanation(bad, metrics, evidence)


def test_projection_retains_comparison_baseline_and_signed_impacts():
    from commerce_hub.modules.intelligence.context.performance import fact_projection
    from commerce_hub.modules.domain.scenarios.performance import raw_metrics
    from commerce_hub.modules.domain.metrics.contribution import calculate_contribution
    from commerce_hub.modules.domain.metrics.advertising import aggregate_advertising
    from performance_samples import finance, ads, comparison
    for bundle, calculator, prefix in ((comparison(finance()), calculate_contribution, "fin"), (comparison(ads()), aggregate_advertising, "ads")):
        raw = raw_metrics(calculator(bundle), bundle["query"], prefix)
        metrics = [{**m, "metricRef": m["metricCode"]} for m in raw]
        assessment = {"metricRefs": [m["metricRef"] for m in metrics]}
        facts, _ = fact_projection({"parameters": {"question": "变化"}}, assessment, metrics, [], [])
        codes = {m["metricCode"] for m in facts["metrics"]}
        assert len(codes) <= 32
        assert (prefix+".contribution_before_ads.baseline" if prefix == "fin" else "ads.spend.baseline") in codes
        assert ("fin.refund_total.impact" if prefix == "fin" else "ads.ctr.delta") in codes


def test_display_does_not_publish_negative_zero():
    from decimal import Decimal
    from commerce_hub.modules.domain.metrics.performance import display
    assert display(Decimal('-0')) == '0.00'
    assert display(Decimal('-0.0000001'), True) == '0.000000'
