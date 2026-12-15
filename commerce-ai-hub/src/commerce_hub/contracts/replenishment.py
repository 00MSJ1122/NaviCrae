"""分析与任务的请求/视图契约。"""

from datetime import datetime

from pydantic import BaseModel, Field

from commerce_hub.contracts.common import IntentCode, TaskState


class AnalysisRequest(BaseModel):
    skuId: str = Field(min_length=1)
    intent: IntentCode | None = None
    question: str | None = None
    warehouse: str | None = None
    asOf: datetime | None = None
    confirmedBy: str | None = None
    scopeAllowed: bool = True


class TaskView(BaseModel):
    id: str
    analysisId: str
    kind: str
    state: TaskState
    stage: str | None = None
    startedAt: datetime | None = None
    finishedAt: datetime | None = None
    durationMs: int | None = None
    error: str | None = None
    question: str | None = None
    elapsedMs: int | None = None


class AnalysisView(BaseModel):
    id: str
    status: TaskState
    stage: str | None = None
    createdAt: datetime
    request: AnalysisRequest
    task: TaskView | None = None
    tasks: list[TaskView] = Field(default_factory=list)
    reportId: str | None = None


class FollowupRequest(BaseModel):
    question: str = Field(min_length=1)
    intent: IntentCode | None = None
