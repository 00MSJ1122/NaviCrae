import asyncio
import json
import math

import httpx
import pytest
from pydantic import ValidationError
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.foundation.errors import HubError


def adapter(handler):
    from commerce_hub.modules.intelligence.retrieval.company.embedding import OllamaEmbedding
    return OllamaEmbedding(Settings(_env_file=None), transport=httpx.MockTransport(handler))


@pytest.mark.parametrize('url', ['https://remote.example', 'http://127.0.0.1.evil.test:11434', 'http://user:pass@127.0.0.1:11434', 'http://127.0.0.1:11434/path'])
def test_embedding_address_must_be_bare_loopback(url):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, knowledge_embedding_url=url)


def test_embedding_uses_real_api_shape_and_records_fingerprint():
    def respond(request):
        assert request.url.host == '127.0.0.1'
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': 'bge-m3:latest', 'digest': 'sha256:abc'}]})
        assert request.url.path == '/api/embed'
        body = json.loads(request.content)
        assert body['model'] == 'bge-m3:latest' and body['truncate'] is False
        assert body['input'] == ['公开问题A', '公开问题B']
        return httpx.Response(200, json={'embeddings': [[1.0] + [0.0]*1023, [0.0, 1.0] + [0.0]*1022]})
    client = adapter(respond)
    async def run():
        assert await client.fingerprint() == {'model': 'bge-m3:latest', 'digest': 'sha256:abc', 'dimension': 1024}
        assert len(await client.embed(['公开问题A', '公开问题B'])) == 2
    asyncio.run(run())


@pytest.mark.parametrize('vectors', [[], [[1.0]*1023], [[0.0]*1024], [[math.nan]*1024], [[True]*1024], [['x']*1024]])
def test_embedding_rejects_malformed_or_fake_vectors(vectors):
    client = adapter(lambda _: httpx.Response(200, json={'embeddings': vectors}) if not any(any(isinstance(v, float) and math.isnan(v) for v in row) for row in vectors) else httpx.Response(200, content=json.dumps({'embeddings': vectors})))
    with pytest.raises(HubError, match='KNOWLEDGE_EMBEDDING_INVALID'):
        asyncio.run(client.embed(['问题']))


def test_embedding_limits_input_before_any_send():
    def unexpected(_):
        pytest.fail('oversize or empty input sent to embedding service')
    client = adapter(unexpected)
    for values in (['x']*17, ['x'*1201], ['  ']):
        with pytest.raises(HubError, match='KNOWLEDGE_EMBEDDING_INPUT'):
            asyncio.run(client.embed(values))


def test_embedding_timeout_redirect_and_response_limit_are_distinct():
    def timeout(request):
        assert request.extensions['timeout']['read'] == 12
        raise httpx.ReadTimeout('local timeout', request=request)
    with pytest.raises(HubError, match='KNOWLEDGE_EMBEDDING_UNAVAILABLE'):
        asyncio.run(adapter(timeout).embed(['问题'], query=True))
    with pytest.raises(HubError, match='KNOWLEDGE_EMBEDDING_UNAVAILABLE'):
        asyncio.run(adapter(lambda _: httpx.Response(302, headers={'location': 'http://remote.example'})).embed(['问题']))
    with pytest.raises(HubError, match='KNOWLEDGE_EMBEDDING_INVALID'):
        asyncio.run(adapter(lambda _: httpx.Response(200, content=b'x'*(2*1024*1024+1))).embed(['问题']))


def test_embedding_digest_must_exist():
    with pytest.raises(HubError, match='KNOWLEDGE_EMBEDDING_MODEL_MISSING'):
        asyncio.run(adapter(lambda _: httpx.Response(200, json={'models': []})).fingerprint())
