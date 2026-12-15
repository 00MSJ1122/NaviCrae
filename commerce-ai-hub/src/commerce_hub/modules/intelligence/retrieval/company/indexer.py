"""Explicit staged indexing; switches the authoritative active pointer only after verification."""
from datetime import timedelta
from sqlalchemy import select
from commerce_hub.foundation.clock import canonical, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.infrastructure.knowledge_models import KnowledgeGeneration, KnowledgeMember, KnowledgeActiveIndex
from .catalog import snapshot
from .chunking import CHUNKER_VERSION


class KnowledgeIndexer:
    def __init__(self, db, store, settings, embedding, vectors):
        self.db, self.store, self.settings = db, store, settings
        self.embedding, self.vectors = embedding, vectors

    def _authorize(self, scope, session):
        CurrentAccess(self.db).check(scope.to_wire(), session)
        if not has_role(session.get(Actor, scope.actor_id), "DOCUMENT_PUBLISHER"):
            raise HubError('DOCUMENT_PUBLISH_ROLE_REQUIRED', 403)

    @staticmethod
    def _summary(row):
        return {'state':row.state, 'generation':row.id, 'chunkCount':row.chunk_count,
                'embeddingModel':row.embedding_model, 'modelDigest':row.model_digest,
                'dimension':row.dimension, 'collection':row.collection,
                'manifestHash':row.manifest_hash, 'errorCode':row.error_code}

    def status(self, scope):
        with self.db.uow() as tx:
            self._authorize(scope, tx)
            pointer = tx.get(KnowledgeActiveIndex, (scope.tenant_id, scope.environment))
            if not pointer or not pointer.generation_id:
                return {'state':'INDEX_REQUIRED', 'generation':None, 'chunkCount':0}
            return self._summary(tx.get(KnowledgeGeneration, pointer.generation_id))

    def _renew(self, generation_id, build_token):
        with self.db.uow() as tx:
            row = tx.get(KnowledgeGeneration, generation_id, with_for_update=True)
            if (not row or row.state != 'BUILDING' or row.build_token != build_token
                    or not row.lease_until or row.lease_until <= utcnow()):
                raise HubError('KNOWLEDGE_INDEX_LEASE_LOST', 409)
            row.lease_until = utcnow() + timedelta(minutes=5)

    async def build(self, scope, *, retry_generation_id=None):
        with self.db.uow() as tx:
            self._authorize(scope, tx)
        fingerprint = await self.embedding.fingerprint()
        source_hash, chunks = snapshot(self.db, self.store, scope, backfill=True)
        if not chunks:
            raise HubError('KNOWLEDGE_INDEX_EMPTY', 409)
        with self.db.uow() as tx:
            self._authorize(scope, tx)
            key = (scope.tenant_id, scope.environment)
            pointer = tx.get(KnowledgeActiveIndex, key, with_for_update=True)
            if not pointer:
                pointer = KnowledgeActiveIndex(tenant_id=scope.tenant_id, environment=scope.environment)
                tx.add(pointer)
                tx.flush()
            previous = pointer.generation_id
            active = tx.get(KnowledgeGeneration, previous) if previous else None
            if (not retry_generation_id and active and active.state == 'ACTIVE'
                    and active.source_fingerprint == source_hash
                    and active.model_digest == fingerprint['digest']
                    and active.embedding_model == fingerprint['model']
                    and active.chunker_version == CHUNKER_VERSION
                    and active.dimension == fingerprint['dimension']
                    and active.chunk_count == len(chunks)
                    and active.collection == self.settings.knowledge_milvus_collection):
                return self._summary(active)
            pending = tx.scalar(select(KnowledgeGeneration).where(
                KnowledgeGeneration.tenant_id == scope.tenant_id,
                KnowledgeGeneration.environment == scope.environment,
                KnowledgeGeneration.state == 'BUILDING').with_for_update())
            if pending:
                if pending.lease_until and pending.lease_until > utcnow():
                    raise HubError('KNOWLEDGE_INDEX_IN_PROGRESS', 409)
                pending.state, pending.error_code = 'FAILED', 'KNOWLEDGE_INDEX_LEASE_EXPIRED'
                pending.build_token, pending.lease_until = None, None
                tx.flush()
            if retry_generation_id:
                generation = tx.get(KnowledgeGeneration, retry_generation_id, with_for_update=True)
                if (not generation or generation.tenant_id != scope.tenant_id
                        or generation.environment != scope.environment or generation.state != 'FAILED'
                        or generation.source_fingerprint != source_hash
                        or generation.model_digest != fingerprint['digest']
                        or generation.embedding_model != fingerprint['model']
                        or generation.dimension != fingerprint['dimension']
                        or generation.collection != self.settings.knowledge_milvus_collection
                        or generation.chunker_version != CHUNKER_VERSION
                        or generation.chunk_count != len(chunks)): 
                    raise HubError('KNOWLEDGE_INDEX_RETRY_CONFLICT', 409)
                generation.state, generation.error_code = 'BUILDING', None
            else:
                generation = KnowledgeGeneration(id=new_id(), tenant_id=scope.tenant_id,
                    environment=scope.environment, source_fingerprint=source_hash,
                    embedding_model=fingerprint['model'], model_digest=fingerprint['digest'],
                    dimension=fingerprint['dimension'], chunker_version=CHUNKER_VERSION,
                    collection=self.settings.knowledge_milvus_collection, state='BUILDING', chunk_count=len(chunks))
                tx.add(generation)
                tx.flush()
                for chunk in chunks:
                    tx.add(KnowledgeMember(generation_id=generation.id, chunk_id=chunk['chunk_id'],
                        version_id=chunk['version_id'], chunk_hash=chunk['chunk_hash']))
            generation_id = generation.id
            build_token = new_id()
            generation.build_token = build_token
            generation.lease_until = utcnow() + timedelta(minutes=5)
        try:
            await self.vectors.ensure_collection()
            expected = {}
            for start in range(0, len(chunks), 16):
                self._renew(generation_id, build_token)
                batch = chunks[start:start+16]
                dense = await self.embedding.embed([c['index_text'] for c in batch])
                rows = []
                for chunk, vector in zip(batch, dense, strict=True):
                    row = {k:v for k,v in chunk.items() if k != 'index_text'}
                    row.update(vector_id=generation_id+'-'+chunk['chunk_id'], generation_id=generation_id,
                               tenant_id=scope.tenant_id, environment=scope.environment, dense_vector=vector)
                    rows.append(row)
                    expected[row['vector_id']] = row
                self._renew(generation_id, build_token)
                await self.vectors.upsert(rows)
            await self.vectors.verify_generation(generation_id, expected)
            if await self.embedding.fingerprint() != fingerprint:
                raise HubError('KNOWLEDGE_INDEX_MODEL_CHANGED', 409)
            manifest = {'generation':generation_id, 'sourceFingerprint':source_hash, 'embedding':fingerprint,
                        'chunkerVersion':CHUNKER_VERSION, 'chunks':[
                            {k:v for k,v in row.items() if k != 'dense_vector'} for row in expected.values()]}
            artifact = self.store.put_immutable(canonical(manifest).encode('utf-8'))
            with self.db.uow() as tx:
                self._authorize(scope, tx)
                pointer = tx.get(KnowledgeActiveIndex, key, with_for_update=True)
                current_hash, _ = snapshot(self.db, self.store, scope, session=tx)
                if current_hash != source_hash or pointer.generation_id != previous:
                    raise HubError('KNOWLEDGE_INDEX_SOURCE_CHANGED', 409)
                generation = tx.get(KnowledgeGeneration, generation_id, with_for_update=True)
                if (generation.state != 'BUILDING' or generation.build_token != build_token
                        or not generation.lease_until or generation.lease_until <= utcnow()):
                    raise HubError('KNOWLEDGE_INDEX_LEASE_LOST', 409)
                generation.state, generation.activated_at = 'ACTIVE', utcnow()
                generation.build_token, generation.lease_until = None, None
                generation.manifest_ref, generation.manifest_hash = artifact.path, artifact.content_hash
                if previous:
                    tx.get(KnowledgeGeneration, previous).state = 'RETIRED'
                pointer.generation_id = generation_id
                result = self._summary(generation)
            return result
        except BaseException as exc:
            with self.db.uow() as tx:
                generation = tx.get(KnowledgeGeneration, generation_id, with_for_update=True)
                if generation and generation.state == 'BUILDING' and generation.build_token == build_token:
                    generation.state = 'FAILED'
                    generation.build_token, generation.lease_until = None, None
                    generation.error_code = exc.code if isinstance(exc, HubError) else 'KNOWLEDGE_INDEX_INTERRUPTED'
            raise
