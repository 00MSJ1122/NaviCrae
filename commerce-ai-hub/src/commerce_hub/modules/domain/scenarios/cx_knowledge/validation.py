import re
from commerce_hub.contracts.validation import validate_contract
from commerce_hub.foundation.errors import HubError


def validate_explanation(explanation, metrics, evidence):
    validate_contract("DomainExplanation", explanation)
    by_id = {e["evidenceId"]: e for e in evidence}
    by_metric = {m["metricRef"]: m for m in metrics}
    if not explanation["findings"] or explanation["hypotheses"] or explanation["comparisonRefs"]:
        raise HubError("EXPLANATION_UNSUPPORTED", 409)
    free_text = " ".join([explanation["summary"], *explanation["recommendationNotes"]])
    if re.search(
        r"[0-9]|已批准|退款成功|已经发送|自动办理|认证通过|合规通过|refund approved", free_text, re.I
    ):
        raise HubError("UNSUPPORTED_PROMISE_OR_NUMBER", 409)
    for claim in explanation["findings"]:
        ids = claim["evidenceIds"]
        if not set(ids) <= set(by_id):
            raise HubError("CITATION_SCOPE_DENIED", 409)
        if claim["kind"] == "EVIDENCE":
            if not any(claim["text"] in by_id[eid]["excerpt"] for eid in ids):
                raise HubError("UNSUPPORTED_EVIDENCE_CLAIM", 409)
        else:
            metric = by_metric.get(claim["metricRef"])
            if not metric or not set(metric["evidenceIds"]) <= set(ids) or claim["renderStyle"] != "VALUE":
                raise HubError("METRIC_REFERENCE_INVALID", 409)
