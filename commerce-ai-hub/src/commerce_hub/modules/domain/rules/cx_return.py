from dataclasses import dataclass
from commerce_hub.foundation.clock import digest, parse_time


@dataclass(frozen=True)
class RuleEvaluation:
    rule_result: str
    age_days: int | None
    disposition: str
    reason: str
    data_status: str = "READY"
    rule_version: str | None = None


def evaluate_return(facts, selected, rule, as_of):
    projection = [
        {k: r[k] for k in ("documentId", "version", "metadataHash", "contentHash")} for r in selected
    ]
    compatible = (
        rule.get("version") == "syn-return-v1"
        and rule.get("timezone") == "UTC"
        and rule.get("maxCalendarDays") == 30
        and rule.get("policySetHash") == digest(projection)
    )
    if not compatible:
        return RuleEvaluation("MANUAL_REVIEW", None, "REVIEW_REQUIRED", "RULE_POLICY_VERSION_MISMATCH")
    if not facts.get("deliveredAt"):
        return RuleEvaluation(
            "UNKNOWN", None, "NEEDS_INPUT", "REQUIRED_ORDER_FACT_MISSING", "MISSING", rule["version"]
        )
    age = (parse_time(as_of).date() - parse_time(facts["deliveredAt"]).date()).days
    if age < 0:
        return RuleEvaluation(
            "UNKNOWN", None, "NEEDS_INPUT", "INVALID_EVENT_TIME", "INVALID", rule["version"]
        )
    if not facts.get("itemCondition") or not isinstance(facts.get("exceptionFlags"), list):
        return RuleEvaluation(
            "UNKNOWN", age, "NEEDS_INPUT", "REQUIRED_ORDER_FACT_MISSING", "MISSING", rule["version"]
        )
    if facts["exceptionFlags"] or facts["itemCondition"] != "VERIFIED_ACCEPTABLE":
        return RuleEvaluation(
            "MANUAL_REVIEW",
            age,
            "REVIEW_REQUIRED",
            "EXCEPTION_OR_UNVERIFIED_CONDITION",
            rule_version=rule["version"],
        )
    matches = age <= 30
    return RuleEvaluation(
        "MATCHES_PUBLISHED_RULES" if matches else "DOES_NOT_MATCH_PUBLISHED_RULES",
        age,
        "CONDITIONAL" if matches else "REVIEW_REQUIRED",
        "PUBLISHED_RULE_ONLY",
        rule_version=rule["version"],
    )
