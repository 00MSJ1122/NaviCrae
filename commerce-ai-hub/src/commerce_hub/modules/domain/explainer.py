from commerce_hub.contracts.scenarios import assessment_key as key_for
import copy
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.domain.scenarios.cx_knowledge.validation import validate_explanation


async def explain_prepared(ctx, request, services, prepared):
    value = copy.deepcopy(prepared)
    if value["dataStatus"] != "READY":
        return value
    ctx.required_gaps.extend(value["requiredGaps"])
    for metric in value["metrics"]:
        ctx.metrics[metric["metricRef"]] = metric
    assessment_key = key_for(request["scenario"])
    explanation_input = {
        "scenario": request["scenario"],
        "objective": request["parameters"]["question"],
        "parameters": request,
        "metricRefs": [m["metricRef"] for m in value["metrics"]],
        "qualityArtifactRef": None,
        "evidenceIds": value["evidenceIds"],
        "mode": "DIRECT",
        assessment_key: value[assessment_key],
    }
    try:
        explanation = await services.semantic_analyzer.explain_scenario(explanation_input)
        evidence = services.evidence_sink.contexts(
            ctx.binding["analysisId"], value["evidenceIds"], ctx.manifest
        )
        validator = validate_explanation
        if request["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            from commerce_hub.modules.domain.scenarios.performance_validation import validate_explanation as validator
        validator(explanation, value["metrics"], evidence)
        value["explanation"] = explanation
        value["semanticStatus"] = "VALIDATED"
    except HubError as e:
        if request["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"} and e.code not in {
            "MODEL_NOT_CONFIGURED", "MODEL_PREFLIGHT_REQUIRED", "COST_BUDGET_EXCEEDED",
            "LOGICAL_BUDGET_EXCEEDED", "PHYSICAL_BUDGET_EXCEEDED", "MODEL_NETWORK_UNCERTAIN",
            "MODEL_CONTEXT_LIMIT", "NECESSARY_CONTEXT_LIMIT", "SCHEMA_REPAIR_EXHAUSTED",
            "MODEL_HTTP_ERROR", "MODEL_RESPONSE_INVALID", "UNSUPPORTED_PROMISE_OR_NUMBER",
            "EXPLANATION_UNSUPPORTED", "METRIC_REFERENCE_INVALID", "HYPOTHESIS_SUPPORT_REQUIRED",
            "UNSUPPORTED_EVIDENCE_CLAIM", "CONTRACT_VALIDATION_FAILED"
        }:
            raise
        if e.status == 403 or e.code in {
            "SOURCE_CHANGED",
            "STALE_LEASE",
            "RESPONSE_INTEGRITY_FAILURE",
            "SNAPSHOT_HASH_MISMATCH",
            "FACT_PROJECTION_MISMATCH",
            "FACT_PROJECTION_MISSING",
            "CONTRACT_RELEASE_CHANGED",
            "REQUEST_HASH_MISMATCH",
        }:
            raise
        value["semanticStatus"] = "INCOMPLETE"
        if request["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            value["semanticStatus"] = "NOT_RUN" if e.code in {"MODEL_NOT_CONFIGURED", "MODEL_PREFLIGHT_REQUIRED", "COST_BUDGET_EXCEEDED", "NECESSARY_CONTEXT_LIMIT", "MODEL_CONTEXT_LIMIT"} else "INCOMPLETE"
            return value
        value[assessment_key].setdefault("notices", []).append(
            "语义解释未通过：" + e.code + "，仅提供程序规则与来源摘要。"
        )
    return value
