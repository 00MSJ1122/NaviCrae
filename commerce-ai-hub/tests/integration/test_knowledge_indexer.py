import asyncio
import pytest
from sqlalchemy import select
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.knowledge_models import KnowledgeGeneration
from tests.integration.test_assistant_documents import components, packet


class LocalEmbedding:
    digest = 'model-1'
    fail = False
    async def fingerprint(self):
        return {'model': 'bge-m3:latest', 'digest': self.digest, 'dimension': 1024}
    async def embed(self, texts, **kwargs):
        if self.fail:
            raise HubError('KNOWLEDGE_EMBEDDING_UNAVAILABLE', 503)
        return [[1.0]+[0.0]*1023 for _ in texts]


class LocalVectors:
    def __init__(self):
        self.rows = {}
        self.on_verify = None
    async def ensure_collection(self):
        pass
    async def upsert(self, rows):
        self.rows.update({r['vector_id']:r for r in rows})
    async def verify_generation(self, generation_id, expected):
        assert all(self.rows[k] == value for k, value in expected.items())
        if self.on_verify:
            self.on_verify()


def setup(seeded):
    from commerce_hub.modules.intelligence.retrieval.company.indexer import KnowledgeIndexer
    publisher, reader = components(seeded)
    doc = packet(sourceFilename='员工制度.md')
    publisher.publish(seeded.scope, doc)
    embedding, vectors = LocalEmbedding(), LocalVectors()
    indexer = KnowledgeIndexer(seeded.db, seeded.store, seeded.settings, embedding, vectors)
    return publisher, reader, doc, embedding, vectors, indexer


def test_index_generation_manifest_filename_and_idempotent_build(seeded):
    _, _, _, embedding, vectors, indexer = setup(seeded)
    first = asyncio.run(indexer.build(seeded.scope))
    assert first['state'] == 'ACTIVE' and first['chunkCount'] == 2
    assert all(row['source_filename'] == '员工制度.md' for row in vectors.rows.values())
    assert asyncio.run(indexer.build(seeded.scope))['generation'] == first['generation']
    assert len(vectors.rows) == 2
    assert indexer.status(seeded.scope)['generation'] == first['generation']


def test_failed_new_generation_keeps_old_active_and_can_retry(seeded):
    publisher, _, doc, embedding, vectors, indexer = setup(seeded)
    first = asyncio.run(indexer.build(seeded.scope))
    publisher.publish(seeded.scope, doc.model_copy(update={'version': '2', 'supersedes': ['1']}))
    embedding.fail = True
    with pytest.raises(HubError, match='KNOWLEDGE_EMBEDDING_UNAVAILABLE'):
        asyncio.run(indexer.build(seeded.scope))
    assert indexer.status(seeded.scope)['generation'] == first['generation']
    with seeded.db.uow() as s:
        failed = s.scalar(select(KnowledgeGeneration).where(KnowledgeGeneration.state == 'FAILED'))
        failed_id = failed.id
    embedding.fail = False
    result = asyncio.run(indexer.build(seeded.scope, retry_generation_id=failed_id))
    assert result['generation'] == failed_id and result['state'] == 'ACTIVE'


def test_index_source_changed_during_network_never_activates(seeded):
    publisher, _, doc, _, vectors, indexer = setup(seeded)
    vectors.on_verify = lambda: publisher.publish(seeded.scope, doc.model_copy(update={'version': '2', 'supersedes': ['1']}))
    with pytest.raises(HubError, match='KNOWLEDGE_INDEX_SOURCE_CHANGED'):
        asyncio.run(indexer.build(seeded.scope))
    assert indexer.status(seeded.scope)['state'] == 'INDEX_REQUIRED'


def test_model_digest_change_during_build_prevents_activation(seeded):
    _, _, _, embedding, vectors, indexer = setup(seeded)
    vectors.on_verify = lambda: setattr(embedding, 'digest', 'model-2')
    with pytest.raises(HubError, match='KNOWLEDGE_INDEX_MODEL_CHANGED'):
        asyncio.run(indexer.build(seeded.scope))
    assert indexer.status(seeded.scope)['state'] == 'INDEX_REQUIRED'


def test_abandoned_building_can_be_resumed_but_live_builder_is_fenced(seeded):
    from datetime import timedelta
    from commerce_hub.foundation.clock import utcnow
    from commerce_hub.infrastructure.knowledge_models import KnowledgeActiveIndex
    _, _, _, _, _, indexer = setup(seeded)
    first = asyncio.run(indexer.build(seeded.scope))
    with seeded.db.uow() as tx:
        row = tx.get(KnowledgeGeneration,first['generation'])
        row.state = 'BUILDING'
        row.lease_until = utcnow() - timedelta(minutes=1)
        row.build_token = 'abandoned'
        tx.get(KnowledgeActiveIndex,(seeded.scope.tenant_id,seeded.scope.environment)).generation_id = None
    resumed = asyncio.run(indexer.build(seeded.scope,retry_generation_id=first['generation']))
    assert resumed['generation'] == first['generation'] and resumed['state'] == 'ACTIVE'
    with seeded.db.uow() as tx:
        row = tx.get(KnowledgeGeneration,first['generation'])
        row.state = 'BUILDING'
        row.lease_until = utcnow() + timedelta(minutes=5)
    with pytest.raises(HubError,match='KNOWLEDGE_INDEX_IN_PROGRESS'):
        asyncio.run(indexer.build(seeded.scope,retry_generation_id=first['generation']))


def test_expired_worker_cannot_fail_new_lease_owner(seeded):
    _, _, _, embedding, vectors, indexer = setup(seeded)
    async def steal_lease(texts, **kwargs):
        with seeded.db.uow() as tx:
            row=tx.scalar(select(KnowledgeGeneration).where(KnowledgeGeneration.state=='BUILDING'))
            row.build_token='new-owner'
        return [[1.0]+[0.0]*1023 for _ in texts]
    embedding.embed=steal_lease
    with pytest.raises(HubError,match='KNOWLEDGE_INDEX_LEASE_LOST'):
        asyncio.run(indexer.build(seeded.scope))
    with seeded.db.uow() as tx:
        row=tx.scalar(select(KnowledgeGeneration))
        assert row.state=='BUILDING' and row.build_token=='new-owner'
    assert not vectors.rows


def test_index_requires_current_publisher_role(seeded):
    _, _, _, _, vectors, indexer = setup(seeded)
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['ANALYST']
    with pytest.raises(HubError, match='DOCUMENT_PUBLISH_ROLE_REQUIRED'):
        asyncio.run(indexer.build(seeded.scope))
    assert vectors.rows == {}
