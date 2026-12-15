"""Project-isolated Milvus REST v2 adapter; authority remains in MySQL."""
import json
import math
import httpx
from commerce_hub.foundation.errors import HubError
from .types import SearchHit

OWNER = 'commerce-ai-hub/company-knowledge/v1'
STR_FIELDS = {'vector_id': 128, 'tenant_id': 256, 'environment': 64,
              'generation_id': 64, 'version_id': 64, 'section_id': 64,
              'chunk_id': 64, 'chunk_hash': 64, 'source_filename': 1024}
OUTPUT_FIELDS = [key for key in STR_FIELDS if key != 'vector_id']


class MilvusVectors:
    def __init__(self, settings, transport=None):
        self.settings, self.transport = settings, transport
        self.collection = settings.knowledge_milvus_collection

    async def _call(self, endpoint, payload=None, *, timeout=5):
        body = {'collectionName': self.collection, **(payload or {})}
        token = self.settings.knowledge_milvus_token.get_secret_value()
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        try:
            async with httpx.AsyncClient(base_url=self.settings.knowledge_milvus_url,
                    transport=self.transport, timeout=timeout, trust_env=False,
                    follow_redirects=False, headers=headers) as client:
                async with client.stream('POST', '/v2/vectordb/' + endpoint, json=body) as response:
                    if response.status_code != 200:
                        raise HubError('KNOWLEDGE_MILVUS_UNAVAILABLE', 503)
                    data = bytearray()
                    async for part in response.aiter_bytes():
                        data.extend(part)
                        if len(data) > 4*1024*1024:
                            raise HubError('KNOWLEDGE_MILVUS_INVALID', 502)
            result = json.loads(data)
            if not isinstance(result, dict) or result.get('code') != 0:
                raise HubError('KNOWLEDGE_MILVUS_UNAVAILABLE', 503)
            return result.get('data')
        except httpx.HTTPError as exc:
            raise HubError('KNOWLEDGE_MILVUS_UNAVAILABLE', 503) from exc
        except (TypeError, ValueError) as exc:
            raise HubError('KNOWLEDGE_MILVUS_INVALID', 502) from exc

    async def ensure_collection(self):
        exists = await self._call('collections/has')
        if not isinstance(exists, dict) or 'has' not in exists:
            raise HubError('KNOWLEDGE_MILVUS_INVALID', 502)
        if not exists['has']:
            fields = [{'fieldName': key, 'dataType': 'VarChar',
                       'isPrimary': key == 'vector_id', 'elementTypeParams': {'max_length': str(size)}}
                      for key, size in STR_FIELDS.items()]
            fields.append({'fieldName': 'dense_vector', 'dataType': 'FloatVector',
                           'elementTypeParams': {'dim': '1024'}})
            await self._call('collections/create', {'schema': {'autoId': False,
                'enabledDynamicField': False, 'description': OWNER, 'fields': fields},
                'description': OWNER,
                'indexParams': [{'fieldName': 'dense_vector', 'indexName': 'company_dense',
                                 'metricType': 'COSINE', 'params': {'index_type': 'FLAT'}}],
                'params': {'consistencyLevel': 'Strong'}}, timeout=30)
        description = await self._call('collections/describe')
        self._validate_schema(description)
        await self._call('collections/load', timeout=30)

    @staticmethod
    def _validate_schema(description):
        try:
            fields = {row['name']: row for row in description['fields']}
            valid = (description['description'] == OWNER and not description.get('autoId')
                     and not description.get('enableDynamicField')
                     and set(fields) == set(STR_FIELDS) | {'dense_vector'})
            for name, size in STR_FIELDS.items():
                row = fields[name]
                params = {p['key']: p['value'] for p in row.get('params', [])}
                valid = valid and row['type'] == 'VarChar' and int(params['max_length']) >= size
                valid = valid and bool(row.get('primaryKey')) == (name == 'vector_id')
            vector = fields['dense_vector']
            valid = valid and vector['type'] == 'FloatVector' and any(
                p['key'] == 'dim' and str(p['value']) == '1024' for p in vector['params'])
            valid = valid and any(i['fieldName'] == 'dense_vector' and i['metricType'] == 'COSINE'
                                  for i in description.get('indexes', []))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise HubError('KNOWLEDGE_MILVUS_SCHEMA_CONFLICT', 409)

    async def upsert(self, rows: list[dict]):
        if not rows or len(rows) > 256:
            raise HubError('KNOWLEDGE_MILVUS_INPUT', 400)
        for row in rows:
            if set(row) != set(STR_FIELDS) | {'dense_vector'}:
                raise HubError('KNOWLEDGE_MILVUS_INPUT', 400)
            self._validate_vector(row['dense_vector'])
            if any(not isinstance(row[k], str) or len(row[k].encode()) > size for k, size in STR_FIELDS.items()):
                raise HubError('KNOWLEDGE_MILVUS_INPUT', 400)
        await self._call('entities/upsert', {'data': rows}, timeout=30)

    @staticmethod
    def _validate_vector(vector):
        if (not isinstance(vector, list) or len(vector) != 1024
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
                or sum(v*v for v in vector) <= 0):
            raise HubError('KNOWLEDGE_MILVUS_INPUT', 400)

    async def verify_generation(self, generation_id: str, expected: dict[str, dict]):
        await self._call('collections/flush', timeout=30)
        await self._call('collections/load', timeout=30)
        filter_text = 'generation_id == ' + json.dumps(generation_id)
        rows = []
        for offset in range(0, len(expected) + 1, 256):
            page = await self._call('entities/query', {'filter': filter_text, 'outputFields': ['vector_id', *OUTPUT_FIELDS],
                'limit': 256, 'offset': offset, 'consistencyLevel': 'Strong'}, timeout=15)
            if not isinstance(page, list):
                raise HubError('KNOWLEDGE_MILVUS_INVALID', 502)
            rows.extend(page)
            if len(page) < 256:
                break
        if len(rows) != len(expected) or {row.get('vector_id') for row in rows} != set(expected):
            raise HubError('KNOWLEDGE_INDEX_MISMATCH', 409)
        for row in rows:
            if any(row.get(key) != value for key, value in expected[row['vector_id']].items() if key != 'dense_vector'):
                raise HubError('KNOWLEDGE_INDEX_MISMATCH', 409)

    async def search(self, vector, *, tenant_id, environment, generation_id, chunk_ids, limit=20):
        self._validate_vector(vector)
        if not chunk_ids or len(chunk_ids) > 256 or not 1 <= limit <= 20:
            raise HubError('KNOWLEDGE_MILVUS_INPUT', 400)
        filters = ' and '.join(f'{key} == {json.dumps(value)}' for key, value in (
            ('tenant_id', tenant_id), ('environment', environment), ('generation_id', generation_id)))
        filters += ' and chunk_id in ' + json.dumps(chunk_ids)
        rows = await self._call('entities/search', {'data': [vector], 'annsField': 'dense_vector',
            'filter': filters, 'limit': limit, 'outputFields': OUTPUT_FIELDS,
            'consistencyLevel': 'Strong', 'searchParams': {'metricType': 'COSINE', 'params': {}}})
        if not isinstance(rows, list):
            raise HubError('KNOWLEDGE_MILVUS_INVALID', 502)
        result = []
        for row in rows:
            if (not isinstance(row, dict) or row.get('chunk_id') not in chunk_ids
                    or row.get('tenant_id') != tenant_id or row.get('environment') != environment
                    or row.get('generation_id') != generation_id):
                raise HubError('KNOWLEDGE_INDEX_MISMATCH', 409)
            score = row.get('distance')
            if type(score) not in (int, float) or not math.isfinite(score):
                raise HubError('KNOWLEDGE_MILVUS_INVALID', 502)
            result.append(SearchHit(row['chunk_id'], row['section_id'], float(score), 'DENSE', row))
        return result
