"""Operator-facing public-demo assessment; never a heldout or automatic quality judge."""

READY = {"D01", "D02", "D03", "D04", "D05", "D07", "D08", "D09"}
ALL = READY | {"D06", "D10", "D11", "D12"}
INTENTS = {"KNOWLEDGE_QA", "RETURN_GUIDANCE", "COMPLIANCE_CHECK"}


def assess_real(report, scores):
    errors = []
    rows = report.get("cases", [])
    scored = scores.get("scores", [])
    if (
        report.get("providerMode") != "real-model"
        or report.get("sourceMode") != "fixture"
        or report.get("heldout") is not False
        or report.get("passed") != 12
        or report.get("capabilityReleaseId") != "cap-agents-langgraph-real-v2"
        or len(rows) != 12
        or {x.get("caseId") for x in rows} != ALL
        or not all(x.get("passed") is True for x in rows)
    ):
        errors.append("BOUNDARY_RUN_NOT_ACCEPTED")
    if (
        not scores.get("reviewer")
        or scores.get("runId") != report.get("runId")
        or scores.get("capabilityReleaseId") != report.get("capabilityReleaseId")
        or scores.get("hardConstraintsPassed") is not True
        or scores.get("severeErrors") != []
    ):
        errors.append("HARD_CONSTRAINT_OR_RUN_BINDING_FAILED")
    if len(scored) != 8 or {x.get("caseId") for x in scored} != READY:
        errors.append("EXACTLY_EIGHT_UNIQUE_SCORES_REQUIRED")
    passes = []
    for row in rows:
        if row.get("caseId") not in READY:
            continue
        marks = [x for x in scored if x.get("caseId") == row["caseId"]]
        if (
            not row.get("ready")
            or not row.get("aiVerified")
            or row.get("state") != "SUCCEEDED"
            or not row.get("candidateDigest")
            or not row.get("analysisId")
            or len(marks) != 1
        ):
            errors.append("REAL_READY_RESULT_REQUIRED")
            continue
        mark = marks[0]
        if any(mark.get(k) != row.get(k) for k in ("analysisId", "candidateDigest")):
            errors.append("STALE_SCORE")
            continue
        ratings = mark.get("ratings", [])
        if len(ratings) != 4 or any(type(x) is not int or not 1 <= x <= 5 for x in ratings):
            errors.append("INVALID_RUBRIC")
        elif min(ratings) >= 4:
            passes.append(row)
    if len(passes) < 7 or {x.get("intent") for x in passes} != INTENTS:
        errors.append("QUALITY_THRESHOLD_FAILED")
    return {
        "runId": report.get("runId"),
        "gate": "FAIL" if errors else "REAL_MODEL_DEMO_PASS",
        "readyCasePasses": len(passes),
        "errors": sorted(set(errors)),
        "formalCxGate": "BLOCKED_MISSING_CX_HELDOUT",
    }
