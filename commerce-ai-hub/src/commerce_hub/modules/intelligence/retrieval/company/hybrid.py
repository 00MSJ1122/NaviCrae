"""Current-ACL BM25+dense retrieval; degradation is explicit, never disguised fusion."""
import asyncio
from commerce_hub.foundation.errors import HubError
from .lexical import bm25, rrf, tokenize
from .types import KnowledgeSearchResult
from .relevance import requires_unavailable_fact

DEGRADABLE = {'KNOWLEDGE_EMBEDDING_UNAVAILABLE', 'KNOWLEDGE_EMBEDDING_MODEL_MISSING',
              'KNOWLEDGE_MILVUS_UNAVAILABLE', 'KNOWLEDGE_INDEX_REQUIRED',
              'KNOWLEDGE_INDEX_MODEL_CHANGED', 'KNOWLEDGE_QUERY_TIMEOUT'}


class HybridDocumentReader:
    def __init__(self, reader, settings, embedding, vectors):
        self.reader, self.settings = reader, settings
        self.embedding, self.vectors = embedding, vectors

    query_timeout = 25

    async def search(self, scope, query, types):
        try:
            async with asyncio.timeout(self.query_timeout):
                return await self._search(scope, query, types)
        except TimeoutError:
            return KnowledgeSearchResult([], {'mode':'BM25_ONLY', 'keywordHitCount':0, 'vectorHitCount':0,
                'fusion':None, 'embeddingModel':self.settings.knowledge_embedding_model,
                'embeddingDimension':1024, 'embeddingCalls':0, 'generation':None,
                'degradedReason':'KNOWLEDGE_QUERY_TIMEOUT'})

    async def _search(self, scope, query, types):
        candidates = await asyncio.to_thread(self.reader.visible_chunks, scope, types)
        by_id = {hit['chunkId']:hit for hit in candidates}
        documents = {key:hit['indexText'] for key,hit in by_id.items()}
        keyword = bm25(query, documents)
        diagnostics = {'mode':'HYBRID', 'keywordHitCount':len(keyword), 'vectorHitCount':0,
                       'fusion':'RRF(k=60)', 'embeddingModel':self.settings.knowledge_embedding_model,
                       'embeddingDimension':1024, 'embeddingCalls':0, 'generation':None, 'degradedReason':None}
        if requires_unavailable_fact(query):
            diagnostics.update(mode='BM25_ONLY', fusion=None, degradedReason='QUESTION_REQUIRES_OTHER_SOURCE')
            return KnowledgeSearchResult([], diagnostics)
        if not candidates:
            diagnostics.update(mode='BM25_ONLY', fusion=None, degradedReason='KNOWLEDGE_INDEX_REQUIRED')
            return KnowledgeSearchResult([], diagnostics)
        try:
            async with asyncio.timeout(25):
                active = await asyncio.to_thread(self.reader.active_generation, scope)
                if not active or any(not h['indexed'] for h in candidates):
                    raise HubError('KNOWLEDGE_INDEX_REQUIRED', 409)
                diagnostics['generation'] = active['id']
                fingerprint = await self.embedding.fingerprint()
                if (fingerprint['model'] != active['model'] or fingerprint['digest'] != active['digest']
                        or fingerprint['dimension'] != active['dimension']
                        or active['collection'] != self.settings.knowledge_milvus_collection):
                    raise HubError('KNOWLEDGE_INDEX_MODEL_CHANGED', 409)
                diagnostics['embeddingCalls'] = 1
                dense = (await self.embedding.embed([query], query=True))[0]
                if await self.embedding.fingerprint() != fingerprint:
                    raise HubError('KNOWLEDGE_INDEX_MODEL_CHANGED', 409)
                vector = []
                for start in range(0, len(candidates), 256):
                    keys = [h['chunkId'] for h in candidates[start:start+256]]
                    vector.extend(await self.vectors.search(dense, tenant_id=scope.tenant_id,
                        environment=scope.environment, generation_id=active['id'], chunk_ids=keys, limit=20))
                vector.sort(key=lambda hit:(-hit.score, hit.chunk_id))
                vector = vector[:20]
                for hit in vector:
                    authoritative = by_id.get(hit.chunk_id)
                    if (not authoritative or hit.metadata.get('chunk_hash') != authoritative['chunkHash']
                            or hit.metadata.get('source_filename') != (authoritative['sourceFilename'] or '')
                            or hit.metadata.get('version_id') != authoritative['versionId']
                            or hit.section_id != authoritative['id']):
                        raise HubError('KNOWLEDGE_INDEX_MISMATCH', 409)
                vector = [hit for hit in vector if hit.score >= self.settings.knowledge_dense_min_score]
                diagnostics['vectorHitCount'] = len(vector)
                eligible = {hit.chunk_id for hit in vector}
                ranked = rrf([h for h in keyword if h.chunk_id in eligible], vector)
        except TimeoutError:
            diagnostics['degradedReason'] = 'KNOWLEDGE_QUERY_TIMEOUT'
            ranked = self._degraded(query, keyword, documents, diagnostics)
        except HubError as exc:
            if exc.code not in DEGRADABLE:
                raise
            diagnostics['degradedReason'] = exc.code
            ranked = self._degraded(query, keyword, documents, diagnostics)
        # Re-check current authorization and content after slow remote work.
        refreshed_rows = await asyncio.to_thread(self.reader.visible_chunks, scope, types)
        refreshed = {hit['chunkId']:hit for hit in refreshed_rows}
        if diagnostics['mode'] == 'HYBRID':
            current_active = await asyncio.to_thread(self.reader.active_generation, scope)
            if not current_active or current_active['id'] != diagnostics['generation']:
                raise HubError('KNOWLEDGE_INDEX_SOURCE_CHANGED', 409)
        hits = []
        for rank in ranked:
            before, current = by_id[rank.chunk_id], refreshed.get(rank.chunk_id)
            if not current:
                raise HubError('DOCUMENT_EVIDENCE_DENIED', 403)
            if (before['chunkHash'] != current['chunkHash']
                    or before['contentHash'] != current['contentHash']
                    or before['sourceFilename'] != current['sourceFilename']):
                raise HubError('KNOWLEDGE_INDEX_MISMATCH', 409)
            hits.append({k:v for k,v in current.items() if k not in {'indexText', 'indexed'}})
        return KnowledgeSearchResult(hits, diagnostics)

    def _degraded(self, query, keyword, documents, diagnostics):
        diagnostics.update(mode='BM25_ONLY', fusion=None, vectorHitCount=0)
        query_terms = {t for t in tokenize(query) if len(t) >= 2}
        return [h for h in keyword if len(query_terms & set(tokenize(documents[h.chunk_id])))
                >= self.settings.knowledge_bm25_min_terms][:5]
