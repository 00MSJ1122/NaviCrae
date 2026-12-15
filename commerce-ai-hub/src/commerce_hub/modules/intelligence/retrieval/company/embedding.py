"""Bounded local Ollama embedding, independent of paid chat accounting."""
import json
import math
import httpx
from commerce_hub.foundation.errors import HubError


class OllamaEmbedding:
    def __init__(self, settings, transport=None):
        self.settings, self.transport = settings, transport

    async def _request(self, method, path, *, body=None, query=False):
        timeout = 12 if query else 120
        try:
            async with httpx.AsyncClient(base_url=self.settings.knowledge_embedding_url,
                    transport=self.transport, trust_env=False, follow_redirects=False,
                    timeout=timeout) as client:
                async with client.stream(method, path, json=body) as response:
                    if response.status_code != 200:
                        raise HubError('KNOWLEDGE_EMBEDDING_UNAVAILABLE', 503)
                    data = bytearray()
                    async for part in response.aiter_bytes():
                        data.extend(part)
                        if len(data) > 2 * 1024 * 1024:
                            raise HubError('KNOWLEDGE_EMBEDDING_INVALID', 502)
            return json.loads(data)
        except httpx.HTTPError as exc:
            raise HubError('KNOWLEDGE_EMBEDDING_UNAVAILABLE', 503) from exc
        except (ValueError, TypeError) as exc:
            raise HubError('KNOWLEDGE_EMBEDDING_INVALID', 502) from exc

    async def fingerprint(self):
        result = await self._request('GET', '/api/tags', query=True)
        if not isinstance(result, dict) or not isinstance(result.get('models'), list):
            raise HubError('KNOWLEDGE_EMBEDDING_INVALID', 502)
        for model in result['models']:
            if (isinstance(model, dict) and model.get('name') == self.settings.knowledge_embedding_model
                    and isinstance(model.get('digest'), str) and model['digest']):
                return {'model': model['name'], 'digest': model['digest'],
                        'dimension': self.settings.knowledge_embedding_dimension}
        raise HubError('KNOWLEDGE_EMBEDDING_MODEL_MISSING', 503)

    async def embed(self, texts: list[str], *, query=False) -> list[list[float]]:
        if (not texts or len(texts) > 16 or any(not isinstance(t, str) or not t.strip()
                                               or len(t) > 1200 for t in texts)):
            raise HubError('KNOWLEDGE_EMBEDDING_INPUT', 400)
        result = await self._request('POST', '/api/embed', body={
            'model': self.settings.knowledge_embedding_model, 'input': texts, 'truncate': False,
        }, query=query)
        vectors = result.get('embeddings') if isinstance(result, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise HubError('KNOWLEDGE_EMBEDDING_INVALID', 502)
        for vector in vectors:
            if (not isinstance(vector, list) or len(vector) != self.settings.knowledge_embedding_dimension
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
                    or sum(v*v for v in vector) <= 0):
                raise HubError('KNOWLEDGE_EMBEDDING_INVALID', 502)
        return vectors
