OPERATIONS = {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}


def assessment_key(scenario):
    if scenario == "CONTRIBUTION":
        return "financeAssessment"
    if scenario == "ADS_OPERATIONS":
        return "marketingAssessment"
    if scenario in OPERATIONS:
        return "operationsAssessment"
    return "cxAssessment" if scenario == "CX_KNOWLEDGE" else "replenishmentAssessment"
