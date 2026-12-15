"""调用轨迹：前端 trace 抽屉直接读它。"""

from dataclasses import dataclass, field


@dataclass
class Trace:
    steps: list[str] = field(default_factory=list)
    metric_runs: int = 0
    quality_runs: int = 0
    erp_calls: int = 0
    logical_calls: int = 0
    model_stop: str | None = None
    elapsed_ms: int = 0

    def stage(self, name: str) -> None:
        if not self.steps or self.steps[-1] != name:
            self.steps.append(name)

    def as_dict(self) -> dict:
        return {
            "steps": list(self.steps),
            "metricRuns": self.metric_runs,
            "qualityRuns": self.quality_runs,
            "erpCalls": self.erp_calls,
            "logicalCalls": self.logical_calls,
            "modelStop": self.model_stop,
            "elapsedMs": self.elapsed_ms,
        }
