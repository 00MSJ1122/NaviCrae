"""Management-only authoritative indexing snapshot; employee search uses separate ACL path."""
from sqlalchemy import select
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.modules.intelligence.retrieval.document_reader import DocumentReader
from commerce_hub.infrastructure.knowledge_models import KnowledgeChunk
from .chunks import ensure_chunks
from .chunking import CHUNKER_VERSION

DOCUMENT_TYPES = ['HANDBOOK', 'PROCESS', 'POLICY', 'COMPLIANCE', 'FAQ']


def index_text(version, section, text):
    prefix = f'{version.title}\n{section.title}\n{section.locator}\n'
    # Metadata prefixes may be long; bound the prefix, never truncate source text.
    return prefix[:max(0, 1200-len(text))] + text


def snapshot(db, store, scope, *, backfill=False, session=None):
    if session is None:
        with db.uow() as tx:
            return snapshot(db, store, scope, backfill=backfill, session=tx)
    reader = DocumentReader(db, store)
    sections = reader._visible(session, scope, DOCUMENT_TYPES, management=True)
    rows, source = [], []
    for version, section, _ in sorted(sections, key=lambda r:(r[0].id, r[1].ordinal)):
        source.append([version.id, version.packet_hash, section.id, section.content_hash,
                       version.required_roles, section.required_roles])
        chunks = (ensure_chunks(session, store, section) if backfill else list(session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.section_id == section.id,
                KnowledgeChunk.chunker_version == CHUNKER_VERSION).order_by(KnowledgeChunk.ordinal))))
        if not chunks:
            raise HubError('KNOWLEDGE_INDEX_REQUIRED', 409)
        for chunk in chunks:
            text = store.read(ArtifactRef(chunk.content_ref, chunk.content_hash)).decode('utf-8')
            rows.append({'chunk_id':chunk.id, 'section_id':section.id, 'version_id':version.id,
                         'chunk_hash':chunk.content_hash, 'source_filename':version.source_filename or '',
                         'index_text':index_text(version, section, text)})
    if len(rows) > 2048:
        raise HubError('KNOWLEDGE_CORPUS_LIMIT', 409)
    return digest({'chunkerVersion':CHUNKER_VERSION, 'sources':source,
                   'chunks':[{**{k:v for k,v in row.items() if k != 'index_text'},
                              'embeddingTextHash':digest(row['index_text'].encode('utf-8'))} for row in rows]}), rows
