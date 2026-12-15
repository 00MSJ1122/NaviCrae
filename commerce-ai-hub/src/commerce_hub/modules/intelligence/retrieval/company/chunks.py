"""Persist immutable chunk slices for publication and explicit index backfill."""
from sqlalchemy import select
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.knowledge_models import KnowledgeChunk
from .chunking import CHUNKER_VERSION, split_section


def ensure_chunks(session, store, section):
    existing = list(session.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.section_id == section.id,
        KnowledgeChunk.chunker_version == CHUNKER_VERSION,
    ).order_by(KnowledgeChunk.ordinal)))
    if existing:
        return existing
    text = store.read(ArtifactRef(section.content_ref, section.content_hash)).decode('utf-8')
    rows = []
    for chunk in split_section(section.id, text, section.locator):
        artifact = store.put_immutable(chunk.text.encode('utf-8'))
        row = KnowledgeChunk(id=chunk.id, section_id=section.id, ordinal=chunk.ordinal,
            locator=chunk.locator, start_offset=chunk.start, end_offset=chunk.end,
            content_ref=artifact.path, content_hash=chunk.content_hash,
            chunker_version=CHUNKER_VERSION)
        session.add(row)
        rows.append(row)
    session.flush()
    return rows
