"""Validated stage protocol for financial/advertising handlers on the original graph."""
import copy
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.paths import ROOT
from commerce_hub.foundation.errors import HubError
from commerce_hub.contracts.validation import validate_contract


def contract_set_hash():
    return digest({"assets/contracts/" + name: digest((ROOT / "assets/contracts" / name).read_bytes())
                   for name in ("cx-core.schema.json", "cx-runtime.schema.json", "base-core.schema.json", "base-runtime.schema.json", "tools.schema.json")})


def initial(ctx):
    return {"preparedVersion": "finads-prepared/1", "binding": {
        "inputHash": digest(ctx.manifest["request"]), "snapshotRef": ctx.binding["snapshotRef"],
        "scopeHash": ctx.manifest["scope"]["scopeHash"], "capabilityReleaseId": ctx.binding["capabilityReleaseId"],
        "contractSetHash": ctx.manifest["contractSetHash"], "runtimeVersion": "2.4"},
        "questionKind": ctx.manifest["request"]["parameters"]["questionKind"], "completedStages": [],
        "stageDispositions": [], "work": {"sourceRefs": [], "metrics": [], "evidenceIds": [],
            "requiredGaps": [], "financeWork": None, "marketingWork": None}, "result": None}


def complete(previous, name, *, skipped=False):
    value = copy.deepcopy(previous)
    value["completedStages"].append(name)
    value["stageDispositions"].append({"stage": name, "status": "SKIPPED_NOT_APPLICABLE" if skipped else "EXECUTED",
                                        "reasonCode": "MVP_INTENT_NOT_APPLICABLE" if skipped else None})
    return value


def validate_stage(ctx, handler, previous, value, name):
    if ctx.manifest.get("contractSetHash") != contract_set_hash():
        raise HubError("CONTRACT_RELEASE_CHANGED", 409)
    expected = initial(ctx)
    if (set(value) != set(expected) or value["preparedVersion"] != expected["preparedVersion"]
            or value["binding"] != expected["binding"] or value["questionKind"] != expected["questionKind"]
            or set(value["work"]) != set(expected["work"])):
        raise HubError("PREPARED_BINDING_MISMATCH", 409)
    if previous["binding"] != expected["binding"] or previous["questionKind"] != expected["questionKind"]:
        raise HubError("PREPARED_BINDING_MISMATCH", 409)
    work = value["work"]
    if (not isinstance(work["metrics"], list) or len(work["metrics"]) > 64
            or not isinstance(work["requiredGaps"], list) or len(work["requiredGaps"]) > 16
            or work["sourceRefs"] != ctx.manifest["facts"]):
        raise HubError("PREPARED_WORK_INVALID", 409)
    other = "marketingWork" if handler.work_key == "financeWork" else "financeWork"
    if work[other] is not None:
        raise HubError("PREPARED_WORK_INVALID", 409)
    calculated = work[handler.work_key]
    if calculated is not None and (not isinstance(calculated, dict) or set(calculated) != {
            "current", "baseline", "delta", "impacts", "comparisonGaps", "ruleVersion"}):
        raise HubError("PREPARED_WORK_INVALID", 409)
    prior = previous["completedStages"]
    stages = list(handler.stages)
    if value["completedStages"] != stages[:len(prior) + 1] or value["completedStages"] != prior + [name]:
        raise HubError("STAGE_ORDER_INVALID", 409)
    if value["stageDispositions"][:-1] != previous["stageDispositions"]:
        raise HubError("STAGE_HISTORY_CHANGED", 409)
    if len(value["stageDispositions"]) != len(value["completedStages"]):
        raise HubError("STAGE_DISPOSITION_INVALID", 409)
    skips = {"CONTRIBUTION": {"assess_refund_cost", "reconcile_scope"},
             "ADS_OPERATIONS": {"join_domain_facts", "evaluate_constraints"}}
    skip = name in skips[ctx.manifest["request"]["scenario"]]
    if value["stageDispositions"][-1] != {"stage": name,
            "status": "SKIPPED_NOT_APPLICABLE" if skip else "EXECUTED",
            "reasonCode": "MVP_INTENT_NOT_APPLICABLE" if skip else None}:
        raise HubError("STAGE_DISPOSITION_INVALID", 409)
    if value["result"] is not None:
        result = value["result"]
        if name != "prepare_evidence" and (name not in handler.early_terminal_stages or result["dataStatus"] == "READY"):
            raise HubError("STAGE_RESULT_NOT_ALLOWED", 409)
        validate_contract("DomainResult", result)
        from commerce_hub.contracts.scenarios import assessment_key
        assessment = result[assessment_key(result["scenario"])]
        if (set(assessment["metricRefs"]) - {m["metricRef"] for m in result["metrics"]}
                or set(assessment["evidenceIds"]) - set(result["evidenceIds"])
                or set(assessment["requiredGapRefs"]) - {g["requirementId"] for g in result["requiredGaps"]}):
            raise HubError("ASSESSMENT_REFERENCE_INVALID", 409)
    elif name == stages[-1]:
        raise HubError("STAGE_RESULT_MISSING", 409)
    return value
