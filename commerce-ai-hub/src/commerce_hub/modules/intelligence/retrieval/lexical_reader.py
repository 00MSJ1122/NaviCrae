import json
import re
from sqlalchemy import select
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import KnowledgeDocument
from commerce_hub.modules.intelligence.knowledge.catalog import list_policy_metadata


def tokens(text):
    out = set(re.findall(r"[a-z0-9]+", text.lower()))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        out.update(run[i : i + 2] for i in range(len(run) - 1))
    return out


def rank_chunks(question, chunks):
    query = tokens(question)
    ranked = [(len(query & tokens(c["text"])), c) for c in chunks]
    ranked = [(score, c) for score, c in ranked if score > 0]
    ranked.sort(key=lambda x: (-x[0], x[1]["documentId"], x[1]["chunkId"]))
    if not ranked:
        raise HubError("EVIDENCE_GAP", 409)
    return [c for _, c in ranked[:8]]


class LexicalKnowledgeReader:
    def __init__(self, db, store):
        self.db, self.store = db, store

    def list_policy_metadata(self, manifest):
        scope = manifest["scope"]
        families = manifest["policyRelease"]["requiredFamilies"][manifest["request"]["parameters"]["intent"]]
        refs = list_policy_metadata(manifest, families)
        result = []
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope, s)
            for ref in refs:
                row = s.get(KnowledgeDocument, ref["id"])
                if (
                    not row
                    or row.tenant_id != scope["tenantId"]
                    or row.environment != scope["environment"]
                    or not set(row.store_ids) & set(scope["storeIds"])
                ):
                    continue
                if (
                    row.metadata_hash != ref["metadataHash"]
                    or digest(row.metadata_json) != ref["metadataHash"]
                ):
                    raise HubError("SOURCE_CHANGED", 409)
                if row.revoked:
                    continue
                result.append(ref)
        return result

    def read_selected(self, manifest, ref, s):
        scope = manifest["scope"]
        members = {r["id"]: r for r in manifest["knowledge"]}
        if ref["id"] not in members or ref != members[ref["id"]]:
            raise HubError("SNAPSHOT_MEMBER_REQUIRED", 403)
        row = s.scalar(select(KnowledgeDocument).where(KnowledgeDocument.id == ref["id"]).with_for_update())
        if (
            not row
            or row.revoked
            or row.tenant_id != scope["tenantId"]
            or row.environment != scope["environment"]
            or not set(row.store_ids) & set(scope["storeIds"])
        ):
            raise HubError("SOURCE_REVOKED", 403)
        if (
            row.content_hash != ref["contentHash"]
            or row.metadata_hash != ref["metadataHash"]
            or digest(row.metadata_json) != ref["metadataHash"]
        ):
            raise HubError("SOURCE_CHANGED", 409)
        body = self.store.read(ArtifactRef(row.content_ref, row.content_hash))
        chunks = []
        for c in json.loads(body):
            if digest(c["text"].encode()) != c["contentHash"]:
                raise HubError("SOURCE_HASH_MISMATCH", 409)
            chunks.append(
                {
                    **c,
                    "documentId": row.document_id,
                    "version": row.version,
                    "knowledgeId": row.id,
                    "documentRef": ref,
                }
            )
        return chunks

    def retrieve(self, manifest, selected):
        chunks = []
        with self.db.uow() as s:
            CurrentAccess(self.db).check(manifest["scope"], s)
            for ref in sorted(selected, key=lambda r: r["id"]):
                chunks.extend(self.read_selected(manifest, ref, s))
        return rank_chunks(manifest["request"]["parameters"]["question"], chunks)

    def resolve_source(self, manifest, source, s):
        if source["kind"] != "KNOWLEDGE" or source["sourceSystem"] != "LOCAL_APPROVED":
            raise HubError("SOURCE_KIND_DENIED", 403)
        refs = [
            r
            for r in manifest["knowledge"]
            if r["documentId"] == source["sourceId"] and r["version"] == source["sourceVersion"]
        ]
        if len(refs) != 1:
            raise HubError("SNAPSHOT_MEMBER_REQUIRED", 403)
        chunks = self.read_selected(manifest, refs[0], s)
        matches = [
            c
            for c in chunks
            if c["locator"] == source["locator"] and c["contentHash"] == source["contentHash"]
        ]
        if len(matches) != 1:
            raise HubError("SOURCE_LOCATOR_INVALID", 409)
        return matches[0]["text"].encode()
