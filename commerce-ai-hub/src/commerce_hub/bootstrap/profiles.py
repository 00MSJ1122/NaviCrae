from commerce_hub.foundation.errors import HubError

SCENARIOS = {
    "SUPPLY_OPERATIONS": ("A03", "supply-ops"),
    "SERVICE_OPERATIONS": ("A09", "service-ops"),
    "CX_KNOWLEDGE": ("A09", "cx"),
    "REPLENISHMENT": ("A03", "rp"),
    "CONTRIBUTION": ("A06", "finance"),
    "ADS_OPERATIONS": ("ADS_OPERATIONS", "ads"),
}


def scenario_profile(scenario):
    try:
        return SCENARIOS[scenario]
    except KeyError:
        raise HubError("SCENARIO_NOT_ENABLED") from None


# One role authority consumed by context construction and semantic execution.
ROLE_SPECS = {
    "A03": {"scenarios": ["REPLENISHMENT", "SUPPLY_OPERATIONS"], "taskType": "DOMAIN",
            "outputSchemaRef": "DomainExplanation", "prompt": "rp-system.md", "procedure": None},
    "A09": {"scenarios": ["CX_KNOWLEDGE", "SERVICE_OPERATIONS"], "taskType": "DOMAIN",
            "outputSchemaRef": "DomainExplanation", "prompt": "cx-system.md", "procedure": None},
    "A06": {"scenarios": ["CONTRIBUTION"], "taskType": "DOMAIN", "outputSchemaRef": "DomainExplanation",
            "prompt": "finance-system.md", "procedure": "finance-procedure.md"},
    "ADS_OPERATIONS": {"scenarios": ["ADS_OPERATIONS"], "taskType": "DOMAIN", "outputSchemaRef": "DomainExplanation",
            "prompt": "marketing-system.md", "procedure": "marketing-procedure.md"},
    "A08": {"scenarios": list(SCENARIOS), "taskType": "REVIEW", "outputSchemaRef": "ReviewDraft",
            "prompt": "review-system.md", "procedure": "review-procedure.md"},
}
for _role, _spec in ROLE_SPECS.items():
    _spec.update({"agentId": _role, "mode": "DIRECT", "responseCachePolicy": "NONE",
                  "allowedReadCapabilities": [], "budgetPolicyRef": "original-analysis-budget",
                  "roleValidationPolicyRef": "grounded-explanation/1", "basePolicyRef": "base-policy.md"})


def role_spec(role):
    import copy
    try:
        return copy.deepcopy(ROLE_SPECS[role])
    except KeyError:
        raise HubError("MODEL_ROLE_NOT_ENABLED", 400) from None
