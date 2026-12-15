from typing import TypedDict, Literal


class CxParameters(TypedDict):
    intent: Literal["KNOWLEDGE_QA", "RETURN_GUIDANCE", "COMPLIANCE_CHECK"]
    purpose: Literal["GENERAL_GUIDANCE", "ORDER_ASSESSMENT", "CHECKLIST_REVIEW"]
    question: str
    marketplace: str | None
    jurisdictionCountry: str | None
    jurisdictionRegion: str | None
    productCategory: str | None
    subjectOrderId: str | None
    language: str
    audience: Literal["INTERNAL_ONLY"]


class CxAssessment(TypedDict):
    intent: str
    answerDisposition: str
    returnRuleResult: str | None
    policyIds: list[str]
    ruleVersion: str | None
    requiredHumanRoles: list[str]
    notices: list[str]
    evaluatedAt: str
