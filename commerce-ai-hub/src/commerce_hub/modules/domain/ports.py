from dataclasses import dataclass
from typing import Protocol
from commerce_hub.contracts.analysis import DomainResult
from commerce_hub.contracts.data import SnapshotRef


class SnapshotReader(Protocol):
    def read(self, ref: SnapshotRef, scope: dict) -> dict: ...
    def read_fact(self, ref: dict, scope: dict) -> dict: ...


class KnowledgeEvidenceReader(Protocol):
    def list_policy_metadata(self, manifest: dict) -> list[dict]: ...
    def retrieve(self, manifest: dict, selected: list[dict]) -> list[dict]: ...


class ScenarioHandler(Protocol):
    stages: tuple[str, ...]
    early_terminal_stages: frozenset[str]
    async def run(self, ctx: dict, data: dict, services: object) -> DomainResult: ...


class SemanticAnalyzer(Protocol):
    async def explain_scenario(self, request: dict) -> dict: ...


class StepRunner(Protocol):
    def run(self, binding: dict, key: str, input_value: dict, fn): ...


@dataclass(frozen=True)
class DomainServices:
    snapshot_reader: SnapshotReader
    knowledge_reader: KnowledgeEvidenceReader
    semantic_analyzer: SemanticAnalyzer
    steps: StepRunner
    evidence_sink: object
