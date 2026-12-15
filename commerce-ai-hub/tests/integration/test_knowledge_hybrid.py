import asyncio
import pytest
from sqlalchemy import select
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.knowledge_models import KnowledgeChunk
from commerce_hub.modules.intelligence.retrieval.company.types import SearchHit
from tests.integration.test_knowledge_indexer import setup


def prepared(seeded):
    from commerce_hub.modules.intelligence.retrieval.company.hybrid import HybridDocumentReader
    _, reader, _, embedding, vectors, indexer = setup(seeded)
    asyncio.run(indexer.build(seeded.scope))
    settings = seeded.settings.model_copy(update={'knowledge_retrieval_mode':'HYBRID', 'knowledge_dense_min_score':.55})
    calls = []
    async def search(vector, *, tenant_id, environment, generation_id, chunk_ids, limit=20):
        calls.append(chunk_ids)
        rows = [r for r in vectors.rows.values() if r['chunk_id'] in chunk_ids]
        return [SearchHit(r['chunk_id'],r['section_id'],.90,'DENSE',r) for r in rows]
    vectors.search = search
    hybrid = HybridDocumentReader(reader, settings, embedding, vectors)
    return reader, hybrid, embedding, vectors, calls


def test_current_acl_precedes_bm25_and_milvus_and_filename_is_authoritative(seeded):
    reader, hybrid, _, _, calls = prepared(seeded)
    # Publisher can index all chapters, but employee query is not granted HR implicitly.
    result = asyncio.run(hybrid.search(seeded.scope, '员工年假申请', ['HANDBOOK']))
    assert result.diagnostics['mode'] == 'HYBRID'
    assert result.diagnostics['vectorHitCount'] == 1
    assert result.hits and all('SECRET-SALARY' not in h['text'] for h in result.hits)
    assert all(h['sourceFilename'] == '员工制度.md' and h['chunkId'] for h in result.hits)
    visible_ids = {h['chunkId'] for h in reader.visible_chunks(seeded.scope, ['HANDBOOK'])}
    assert set(calls[0]) == visible_ids and len(visible_ids) == 1


def test_vector_filename_or_hash_conflict_never_returns_answer(seeded):
    _, hybrid, _, vectors, _ = prepared(seeded)
    for row in vectors.rows.values():
        row['source_filename'] = '伪造来源.md'
    with pytest.raises(HubError, match='KNOWLEDGE_INDEX_MISMATCH'):
        asyncio.run(hybrid.search(seeded.scope, '员工年假', ['HANDBOOK']))


def test_embedding_down_degrades_to_explicit_bm25_only(seeded):
    _, hybrid, embedding, _, _ = prepared(seeded)
    embedding.fail = True
    result = asyncio.run(hybrid.search(seeded.scope, '员工年假', ['HANDBOOK']))
    assert result.hits
    assert result.diagnostics['mode'] == 'BM25_ONLY'
    assert result.diagnostics['degradedReason'] == 'KNOWLEDGE_EMBEDDING_UNAVAILABLE'
    assert result.diagnostics['vectorHitCount'] == 0


def test_changed_digest_never_mixes_vectors(seeded):
    _, hybrid, embedding, _, calls = prepared(seeded)
    embedding.digest = 'new-model'
    result = asyncio.run(hybrid.search(seeded.scope, '员工年假', ['HANDBOOK']))
    assert result.diagnostics['mode'] == 'BM25_ONLY'
    assert result.diagnostics['degradedReason'] == 'KNOWLEDGE_INDEX_MODEL_CHANGED'
    assert calls == []


def test_unrelated_query_and_weak_vector_do_not_force_answer(seeded):
    _, hybrid, _, vectors, _ = prepared(seeded)
    async def weak(*args, **kwargs):
        return [SearchHit(r['chunk_id'],r['section_id'],.2,'DENSE',r) for r in vectors.rows.values()
                if r['chunk_id'] in kwargs['chunk_ids']]
    vectors.search = weak
    result = asyncio.run(hybrid.search(seeded.scope, '天文学银河系', ['HANDBOOK']))
    assert result.hits == [] and result.diagnostics['mode'] == 'HYBRID'


def test_role_change_during_vector_search_blocks_result(seeded):
    _, hybrid, _, vectors, _ = prepared(seeded)
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['HR']
    original = vectors.search
    async def revoke(*args, **kwargs):
        result = await original(*args, **kwargs)
        with seeded.db.uow() as s:
            s.get(Actor, seeded.scope.actor_id).roles = ['ANALYST']
        return result
    vectors.search = revoke
    with pytest.raises(HubError, match='DOCUMENT_EVIDENCE_DENIED'):
        asyncio.run(hybrid.search(seeded.scope, '薪酬审核', ['HANDBOOK']))


def test_chunk_hash_and_parent_acl_rechecked_on_evidence(seeded):
    reader, hybrid, _, _, _ = prepared(seeded)
    hit = asyncio.run(hybrid.search(seeded.scope, '员工年假', ['HANDBOOK'])).hits[0]
    assert reader.chunk_evidence(seeded.scope, hit['chunkId'])['chunkHash'] == hit['chunkHash']
    with seeded.db.uow() as s:
        chunk = s.scalar(select(KnowledgeChunk).where(KnowledgeChunk.id == hit['chunkId']))
        chunk.content_hash = '0'*64
    with pytest.raises(HubError):
        reader.chunk_evidence(seeded.scope, hit['chunkId'])
