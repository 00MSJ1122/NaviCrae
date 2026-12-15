from dataclasses import dataclass, field
from typing import TypedDict, Any
from commerce_hub.contracts.cx_knowledge import CxParameters


class ScenarioInput(TypedDict):
    scenario: str
    window: dict[str, str]
    asOf: str
    currency: str
    businessTimezone: str
    skuIds: list[str]
    parameters: CxParameters | dict[str, Any]


DomainResult = dict[str, Any]
ReportCandidate = dict[str, Any]


@dataclass(frozen=True)
class RunContext:
    binding: dict
    manifest: dict
    metrics: dict = field(default_factory=dict)
    required_gaps: list = field(default_factory=list)


@dataclass(frozen=True)
class TaskLease:
    binding: dict
    agent_id: str
    task_type: str
