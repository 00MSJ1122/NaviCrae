from sqlalchemy import select
from commerce_hub.bootstrap.releases import validate_contract
from commerce_hub.foundation.clock import canonical, digest, new_id
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import EvidenceItem
from commerce_hub.modules.analysis.runtime.runtime_store import RuntimeStore


class EvidenceSink:
    def __init__(self, db, store, settings, snapshots, reader):
        self.db, self.store, self.snapshots, self.reader = db, store, snapshots, reader
        self.runtime = RuntimeStore(db, settings)

    def _resolve(self, manifest, source, s):
        validate_contract("SourceRef", source)
        if source["kind"] == "KNOWLEDGE":
            return self.reader.resolve_source(manifest, source, s)
        refs = [
            r
            for r in manifest["facts"]
            if r["sourceSystem"] == source["sourceSystem"]
            and r["sourceId"] == source["sourceId"]
            and r["sourceVersion"] == source["sourceVersion"]
            and r["contentHash"] == source["contentHash"]
        ]
        expected_locator = (
            "performance"
            if manifest["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}
            else "operations"
            if manifest["request"]["scenario"] in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}
            else "sku"
            if manifest["request"]["scenario"] == "REPLENISHMENT"
            else "order"
        )
        if len(refs) != 1 or source["locator"] != expected_locator:
            raise HubError("SNAPSHOT_MEMBER_REQUIRED", 403)
        return canonical(self.snapshots.read_fact(refs[0], manifest["scope"], s)).encode()

    def register(self, lease, source, body):
        if digest(body) != source["contentHash"]:
            raise HubError("SOURCE_HASH_MISMATCH", 409)
        artifact = self.store.put_immutable(body)
        with self.runtime.locked(lease) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            s, a, t, manifest = locked
            if self._resolve(manifest, source, s) != body:
                raise HubError("SOURCE_CONTENT_MISMATCH", 409)
            locator_hash = digest(source)
            old = s.scalar(
                select(EvidenceItem).where(
                    EvidenceItem.analysis_id == a.id, EvidenceItem.locator_hash == locator_hash
                )
            )
            if old:
                return old.id
            row = EvidenceItem(
                id=new_id(),
                analysis_id=a.id,
                source_ref=source,
                artifact_ref=artifact.path,
                content_hash=artifact.content_hash,
                locator_hash=locator_hash,
            )
            s.add(row)
            s.flush()
            return row.id

    def read_verified(self, analysis_id, evidence_ids, manifest, session=None):
        if session is None:
            with self.db.uow() as s:
                self.snapshots.read(
                    {"snapshotId": self._snapshot_id(s, analysis_id), "manifestHash": digest(manifest)},
                    manifest["scope"],
                    s,
                )
                return self.read_verified(analysis_id, evidence_ids, manifest, s)
        s = session
        result = []
        for eid in evidence_ids:
            row = s.get(EvidenceItem, eid)
            if not row or row.analysis_id != analysis_id:
                raise HubError("EVIDENCE_ACCESS_DENIED", 403)
            expected = self._resolve(manifest, row.source_ref, s)
            body = self.store.read(ArtifactRef(row.artifact_ref, row.content_hash))
            if body != expected:
                raise HubError("EVIDENCE_HASH_MISMATCH", 409)
            text = body.decode("utf-8")
            result.append(
                {
                    "evidenceId": eid,
                    "sourceRef": row.source_ref,
                    "excerpt": text,
                    "locator": row.source_ref["locator"],
                }
            )
        return result

    def contexts(self, analysis_id, evidence_ids, manifest, session=None):
        result = self.read_verified(analysis_id, evidence_ids, manifest, session)
        if manifest["request"]["scenario"] in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}:
            import json
            from commerce_hub.modules.integrations.operations import evidence_projection

            for item in result:
                item["excerpt"] = canonical(evidence_projection(json.loads(item["excerpt"])))
        if manifest["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            import json
            for item in result:
                body = json.loads(item["excerpt"])
                projection = {k: body[k] for k in ("schemaVersion", "resource", "query", "sourceMode", "datasetKind", "connectionId", "mappingHash", "sourceVersion", "sourceIssues")}
                projection["periodBasis"] = {key: {k: v for k, v in period.items() if k not in {"orders", "rows"}}
                    for key, period in body["bundle"].items() if key in {"current", "baseline"} and period is not None}
                item["excerpt"] = canonical(projection)
        if any(len(item["excerpt"]) > 4000 for item in result):
            raise HubError("EVIDENCE_CONTEXT_LIMIT", 409)
        return result

    def _snapshot_id(self, s, analysis_id):
        from commerce_hub.infrastructure.mysql import AnalysisRun

        row = s.get(AnalysisRun, analysis_id)
        if not row:
            raise HubError("ANALYSIS_NOT_FOUND", 404)
        return row.snapshot_id

    def guard_for_analysis(self, s, analysis_id, manifest, result):
        for ref in manifest["facts"]:
            self.snapshots.read_fact(ref, manifest["scope"], s)
        self.read_verified(analysis_id, result["evidenceIds"], manifest, s)

    def guard(self, s, lease, result):
        manifest = self.snapshots.read(lease.binding["snapshotRef"], lease.binding["scope"], s)
        self.guard_for_analysis(s, lease.binding["analysisId"], manifest, result)
