"""Opt-in real Ollama+Milvus test; drops only its uniquely owned test collection."""
import asyncio
import os
import uuid
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings

pytestmark = pytest.mark.skipif(os.environ.get('KNOWLEDGE_LIVE_TESTS') != '1', reason='explicit local-service test opt-in')


def test_real_vectors_upsert_verify_filter_and_filename():
    from commerce_hub.modules.intelligence.retrieval.company.embedding import OllamaEmbedding
    from commerce_hub.modules.intelligence.retrieval.company.milvus import MilvusVectors
    name = 'commerce_hub_company_kb_test_' + uuid.uuid4().hex
    settings = Settings(knowledge_milvus_collection=name)
    async def run():
        async with httpx.AsyncClient(base_url=settings.knowledge_milvus_url, trust_env=False, timeout=30) as raw:
            original = (await raw.post('/v2/vectordb/collections/list', json={})).json()['data']
            try:
                vectors = MilvusVectors(settings)
                embedding = OllamaEmbedding(settings)
                await vectors.ensure_collection()
                await vectors.ensure_collection()  # validates existing live schema, not just creation
                values = await embedding.embed(['新员工入职第一天领取设备并完成账户申请。', '差旅报销提交发票和出差审批记录。'])
                rows = [dict(vector_id=f'g1-c{i}', tenant_id='test-t', environment='sandbox', generation_id='g1',
                    version_id='v1', section_id=f's{i}', chunk_id=f'c{i}', chunk_hash=f'h{i}',
                    source_filename='入职流程.md' if i == 0 else '公司制度.md', dense_vector=value)
                    for i, value in enumerate(values)]
                await vectors.upsert(rows)
                await vectors.upsert(rows)
                await vectors.verify_generation('g1', {r['vector_id']:r for r in rows})
                hits = await vectors.search(values[0], tenant_id='test-t', environment='sandbox', generation_id='g1', chunk_ids=['c0'])
                assert len(hits) == 1 and hits[0].chunk_id == 'c0' and hits[0].score > .99
                assert hits[0].metadata['source_filename'] == '入职流程.md'
                assert await vectors.search(values[0], tenant_id='other-t', environment='sandbox', generation_id='g1', chunk_ids=['c0']) == []
            finally:
                assert name.startswith('commerce_hub_company_kb_test_') and name not in original
                response = await raw.post('/v2/vectordb/collections/drop', json={'collectionName':name})
                assert response.json()['code'] == 0
                after = (await raw.post('/v2/vectordb/collections/list', json={})).json()['data']
                assert set(after) == set(original)
    asyncio.run(run())
