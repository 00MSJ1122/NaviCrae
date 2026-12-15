"""Current-ACL lexical reader: scope/version/role filters precede content load and ranking."""
import re
from collections import Counter
from sqlalchemy import select, func
from commerce_hub.foundation.clock import iso
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role, has_roles
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.document_models import DocumentVersion, DocumentSection
from commerce_hub.infrastructure.knowledge_models import (
    KnowledgeChunk, KnowledgeGeneration, KnowledgeMember, KnowledgeActiveIndex,
)
from commerce_hub.modules.intelligence.retrieval.company.chunking import CHUNKER_VERSION


def terms(text):
    normalized = text.casefold()
    tokens = set(re.findall(r'[a-z0-9_-]{2,}', normalized))
    for run in re.findall(r'[\u4e00-\u9fff]+', normalized):
        tokens.update(run[i:i + 2] for i in range(max(1, len(run) - 1)))
    return tokens


class DocumentReader:
    mode = 'LEXICAL'

    def __init__(self, db, store):
        self.db, self.store = db, store

    def _visible(self, s, scope, types, *, management=False):
        CurrentAccess(self.db).check(scope.to_wire(), s)
        actor = s.get(Actor, scope.actor_id)
        if management and not has_role(actor, 'DOCUMENT_PUBLISHER'):
            raise HubError('DOCUMENT_PUBLISH_ROLE_REQUIRED', 403)
        now = s.scalar(select(func.utc_timestamp(6)))
        versions = list(s.scalars(select(DocumentVersion).where(
            DocumentVersion.tenant_id == scope.tenant_id, DocumentVersion.environment == scope.environment,
            DocumentVersion.effective_from <= now)))
        # Supersession is durable after activation, even if the successor later expires or is revoked.
        # Future publications do not hide current policy before their own activation.
        superseded = {(v.document_id, old) for v in versions for old in v.supersedes}
        active = [v for v in versions if (v.document_id, v.version) not in superseded
                  and v.document_type in types and not v.revoked
                  and v.effective_until > now and v.verified_until > now]
        visible = {v.id: v for v in active if management or has_roles(actor, v.required_roles)}
        if not visible:
            return []
        rows = list(s.scalars(select(DocumentSection).where(DocumentSection.version_id.in_(visible))))
        # Never read or rank restricted section content.
        allowed = [(visible[r.version_id], r) for r in rows if management or has_roles(actor, r.required_roles)]
        counts = Counter(v.document_id for v in visible.values())
        return [(v, r, counts[v.document_id] > 1) for v, r in allowed]

    def _hit(self, version, section, conflict):
        text = self.store.read(ArtifactRef(section.content_ref, section.content_hash)).decode('utf-8')
        return {'id': section.id, 'documentId': version.document_id, 'documentType': version.document_type,
                'title': version.title, 'section': section.title, 'version': version.version,
                'effectiveFrom': iso(version.effective_from), 'effectiveUntil': iso(version.effective_until),
                'verifiedUntil': iso(version.verified_until), 'sourceKind': version.source_kind,
                'reviewStatus': version.review_status, 'sourceFilename': version.source_filename,
                'contentHash': section.content_hash, 'documentHash': version.content_hash,
                'locator': section.locator, 'text': text, 'versionConflict': conflict,
                'url': '/assistant/documents/evidence/' + section.id}

    def search(self, scope, query, types):
        tokens = terms(query)
        if not tokens:
            return []
        with self.db.uow() as s:
            candidates = self._visible(s, scope, types)
            ranked = []
            for version, section, conflict in candidates:
                hit = self._hit(version, section, conflict)
                content_score = len(tokens & terms(hit['text']))
                title_score = len(tokens & terms(version.title))
                if content_score or title_score:
                    ranked.append((content_score * 3 + title_score, hit))
            ranked.sort(key=lambda item: (-item[0], item[1]['documentId'], item[1]['version'], item[1]['locator']))
            return [hit for _, hit in ranked[:5]]

    def active_generation(self, scope):
        with self.db.uow() as tx:
            CurrentAccess(self.db).check(scope.to_wire(), tx)
            pointer = tx.get(KnowledgeActiveIndex, (scope.tenant_id, scope.environment))
            generation = tx.get(KnowledgeGeneration, pointer.generation_id) if pointer and pointer.generation_id else None
            if not generation or generation.state != 'ACTIVE':
                return None
            return {'id':generation.id, 'model':generation.embedding_model, 'digest':generation.model_digest,
                    'dimension':generation.dimension, 'collection':generation.collection,
                    'sourceFingerprint':generation.source_fingerprint}

    def visible_chunks(self, scope, types):
        from commerce_hub.modules.intelligence.retrieval.company.catalog import index_text
        with self.db.uow() as tx:
            allowed = self._visible(tx, scope, types)
            if not allowed:
                return []
            section_map = {section.id:(version, section, conflict) for version, section, conflict in allowed}
            rows = list(tx.scalars(select(KnowledgeChunk).where(
                KnowledgeChunk.section_id.in_(section_map), KnowledgeChunk.chunker_version == CHUNKER_VERSION)
                .order_by(KnowledgeChunk.id).limit(2049)))
            if len(rows) > 2048:
                raise HubError('KNOWLEDGE_CORPUS_LIMIT', 409)
            pointer = tx.get(KnowledgeActiveIndex, (scope.tenant_id, scope.environment))
            members = {m.chunk_id:m.chunk_hash for m in tx.scalars(select(KnowledgeMember).where(
                KnowledgeMember.generation_id == pointer.generation_id))} if pointer and pointer.generation_id else {}
            result = []
            for chunk in rows:
                version, section, conflict = section_map[chunk.section_id]
                hit = self._hit(version, section, conflict)
                try:
                    text = self.store.read(ArtifactRef(chunk.content_ref, chunk.content_hash)).decode('utf-8')
                except (ValueError, OSError, UnicodeError) as exc:
                    raise HubError('KNOWLEDGE_INDEX_MISMATCH', 409) from exc
                if text != hit['text'][chunk.start_offset:chunk.end_offset]:
                    raise HubError('KNOWLEDGE_INDEX_MISMATCH', 409)
                hit.update(text=text, chunkId=chunk.id, chunkHash=chunk.content_hash,
                           chunkLocator=chunk.locator, indexText=index_text(version, section, text),
                           versionId=version.id, indexed=members.get(chunk.id) == chunk.content_hash)
                result.append(hit)
            return result

    def chunk_evidence(self, scope, chunk_id):
        candidates = self.visible_chunks(scope, ['HANDBOOK', 'PROCESS', 'POLICY', 'COMPLIANCE', 'FAQ'])
        for hit in candidates:
            if hit['chunkId'] == chunk_id:
                return hit
        raise HubError('DOCUMENT_EVIDENCE_DENIED', 403)

    def evidence(self, scope, evidence_id):
        with self.db.uow() as s:
            allowed = self._visible(s, scope, ['HANDBOOK', 'PROCESS', 'POLICY', 'COMPLIANCE', 'FAQ'])
            for version, section, conflict in allowed:
                if section.id == evidence_id:
                    return self._hit(version, section, conflict)
        raise HubError('DOCUMENT_EVIDENCE_DENIED', 403)
