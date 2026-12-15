import asyncio
import json
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.foundation.errors import HubError


def client(handler):
    from commerce_hub.modules.intelligence.retrieval.company.milvus import MilvusVectors
    return MilvusVectors(Settings(_env_file=None), transport=httpx.MockTransport(handler))


def test_milvus_http_success_with_error_code_is_failure():
    with pytest.raises(HubError, match='KNOWLEDGE_MILVUS_UNAVAILABLE'):
        asyncio.run(client(lambda _: httpx.Response(200, json={'code': 1100, 'message': 'details'})).ensure_collection())


def test_milvus_existing_incompatible_collection_is_not_dropped():
    requests = []
    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith('/has'):
            return httpx.Response(200, json={'code': 0, 'data': {'has': True}})
        return httpx.Response(200, json={'code': 0, 'data': {'fields': [], 'description': 'another project'}})
    with pytest.raises(HubError, match='KNOWLEDGE_MILVUS_SCHEMA_CONFLICT'):
        asyncio.run(client(handler).ensure_collection())
    assert not any('drop' in path or 'create' in path for path in requests)


def test_milvus_search_emits_acl_filter_and_returns_source_metadata():
    def handler(request):
        assert request.url.path.endswith('/entities/search')
        body = json.loads(request.content)
        assert body['consistencyLevel'] == 'Strong'
        assert body['annsField'] == 'dense_vector'
        assert body['limit'] == 20
        assert 'tenant_id == "t1"' in body['filter']
        assert 'chunk_id in ["allowed"]' in body['filter']
        assert body['outputFields'] and 'source_filename' in body['outputFields']
        return httpx.Response(200, json={'code': 0, 'data': [{'id': 'v1', 'distance': .85,
            'chunk_id': 'allowed', 'section_id': 's1', 'chunk_hash': 'abc', 'source_filename': '员工手册.md',
            'tenant_id': 't1', 'environment': 'sandbox', 'generation_id': 'g1', 'version_id': 'ver1'}]})
    result = asyncio.run(client(handler).search([1.0]+[0.0]*1023, tenant_id='t1', environment='sandbox', generation_id='g1', chunk_ids=['allowed']))
    assert result[0].chunk_id == 'allowed' and result[0].score == .85
    assert result[0].metadata['source_filename'] == '员工手册.md'


def test_milvus_rejects_oversize_acl_batch_before_network():
    def unexpected(_):
        pytest.fail('oversize filter sent')
    with pytest.raises(HubError, match='KNOWLEDGE_MILVUS_INPUT'):
        asyncio.run(client(unexpected).search([1.0]*1024, tenant_id='t', environment='sandbox', generation_id='g', chunk_ids=['x']*257))


def test_milvus_rejects_search_returning_unrequested_chunk():
    def handler(_):
        return httpx.Response(200, json={'code': 0, 'data': [{'id': 'x', 'distance': .99, 'chunk_id': 'hidden', 'section_id': 'secret'}]})
    with pytest.raises(HubError, match='KNOWLEDGE_INDEX_MISMATCH'):
        asyncio.run(client(handler).search([1.0]*1024, tenant_id='t', environment='sandbox', generation_id='g', chunk_ids=['allowed']))


def test_milvus_config_rejects_unrelated_collections():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Settings(_env_file=None, knowledge_milvus_collection='kb_documents')
