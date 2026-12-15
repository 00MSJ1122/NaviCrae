"""Hard reference and presentation checks; A08 adds semantic review, not arithmetic."""
import re
from commerce_hub.contracts.validation import validate_contract
from commerce_hub.foundation.errors import HubError


def validate_explanation(explanation, metrics, evidence):
    validate_contract("DomainExplanation", explanation)
    by_metric = {m["metricRef"]: m for m in metrics}
    by_id = {e["evidenceId"]: e for e in evidence}
    free = [explanation["summary"], *explanation["recommendationNotes"], *explanation["limitations"],
            *(h["statement"] for h in explanation["hypotheses"]),
            *(x for h in explanation["hypotheses"] for x in h["missingSupport"])]
    if re.search(r"[0-9]|已批准|自动退款|已调预算|已调出价|保证盈利|确认净利润|已经发送", " ".join(free), re.I):
        raise HubError("UNSUPPORTED_PROMISE_OR_NUMBER", 409)
    if not explanation["findings"]:
        raise HubError("EXPLANATION_UNSUPPORTED", 409)
    for claim in explanation["findings"]:
        ids = set(claim["evidenceIds"])
        if not ids <= set(by_id):
            raise HubError("CITATION_SCOPE_DENIED", 409)
        if claim["kind"] == "METRIC":
            metric = by_metric.get(claim["metricRef"])
            if not metric or metric["value"] is None or not set(metric["evidenceIds"]) <= ids or claim["renderStyle"] != "VALUE":
                raise HubError("METRIC_REFERENCE_INVALID", 409)
        elif not any(claim["text"] in by_id[eid]["excerpt"] for eid in ids):
            raise HubError("UNSUPPORTED_EVIDENCE_CLAIM", 409)
    for hypothesis in explanation["hypotheses"]:
        if not set(hypothesis["evidenceIds"]) <= set(by_id) or not hypothesis["missingSupport"]:
            raise HubError("HYPOTHESIS_SUPPORT_REQUIRED", 409)
    if not set(explanation["comparisonRefs"]) <= set(by_metric):
        raise HubError("METRIC_REFERENCE_INVALID", 409)
