"""Small immutable values shared across indexing and retrieval."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Chunk:
    id: str
    section_id: str
    ordinal: int
    locator: str
    text: str
    content_hash: str
    start: int
    end: int


@dataclass(frozen=True)
class SearchHit:
    chunk_id: str
    section_id: str
    score: float
    channel: str
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class KnowledgeSearchResult:
    hits: list[dict]
    diagnostics: dict
