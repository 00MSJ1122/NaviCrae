"""模型侧输出契约：只允许解释，不允许产生新数字。"""

from typing import Literal

from pydantic import BaseModel, Field


class NeedEvidence(BaseModel):
    topic: str
    reason: str


class ModelClaim(BaseModel):
    text: str
    kind: Literal["METRIC", "RULE", "RISK"]
    metricCode: str | None = None
    evidenceIds: list[str] = Field(default_factory=list)


class DomainExplanation(BaseModel):
    headlines: list[str] = Field(default_factory=list)
    claims: list[ModelClaim] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    needEvidence: list[NeedEvidence] = Field(default_factory=list)


class SchemaRepair(BaseModel):
    """第一次结构校验失败时发给模型的最小修复提示载体。"""

    problems: list[str]
    retryPrompt: str
