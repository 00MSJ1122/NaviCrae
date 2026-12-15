"""Bounded original-text slices; never combines separate ACL-bearing sections."""
import re
from commerce_hub.foundation.clock import digest
from .types import Chunk

CHUNKER_VERSION = 'company-chunks-2'
MAX_CHARS = 900
OVERLAP = 120


def split_section(section_id: str, text: str, locator: str) -> list[Chunk]:
    if not text.strip():
        return []
    result: list[Chunk] = []
    clause_starts = [m.start() for m in re.finditer(r'(?m)^[HOB]\d{2}-\d+ ', text)]
    if len(clause_starts) >= 2:
        boundaries = [0, *clause_starts[1:], len(text)]
        for left, right in zip(boundaries, boundaries[1:]):
            for piece in split_section(section_id, text[left:right], locator):
                ordinal = len(result)
                identity = digest([CHUNKER_VERSION, section_id, ordinal, piece.content_hash])
                result.append(Chunk(identity, section_id, ordinal, f'{locator} · 块{ordinal+1}',
                                    piece.text, piece.content_hash, left+piece.start, left+piece.end))
        return result
    start = 0
    while start < len(text):
        end = min(start + MAX_CHARS, len(text))
        if end < len(text):
            boundary = max(text.rfind('\n', start + 600, end),
                           text.rfind('。', start + 600, end))
            if boundary >= start + 600:
                end = boundary + 1
        content = text[start:end]
        content_hash = digest(content.encode('utf-8'))
        ordinal = len(result)
        chunk_id = digest([CHUNKER_VERSION, section_id, ordinal, content_hash])
        result.append(Chunk(chunk_id, section_id, ordinal,
                            f'{locator} · 块{ordinal + 1}', content,
                            content_hash, start, end))
        if end == len(text):
            break
        start = end - OVERLAP
    return result
