from commerce_hub.modules.integrations.erp_connection import erp_system, dataset_kind, approved_profile
import json
from sqlalchemy import select
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.bootstrap.releases import parse_scenario_input, validate_contract
from commerce_hub.foundation.clock import canonical, digest, new_id, parse_time, iso
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import FactRecord, KnowledgeDocument, AnalysisSnapshot


class SnapshotService:
    def __init__(self, db, store, settings):
        self.db, self.store, self.settings = db, store, settings
        seed = json.loads((ROOT / "fixtures/demo/seed.json").read_text(encoding="utf-8"))
        self.policy_release = seed["policyRelease"]
        rule = self.policy_release["returnRule"]
        selected = [
            {k: d[k] for k in ("documentId", "version", "metadataHash", "contentHash")}
            for d in seed["documents"]
            if d["documentId"] == rule["policyId"] and d["version"] == rule["policyVersion"]
        ]
        rule["policySetHash"] = digest(sorted(selected, key=lambda d: (d["documentId"], d["version"])))

    def freeze(self, request, scope, release, session=None):
        wire = scope.to_wire() if hasattr(scope, "to_wire") else scope
        req = parse_scenario_input(request)
        if session is None:
            with self.db.uow() as s:
                return self.freeze(req, wire, release, s)
        s = session
        CurrentAccess(self.db).check(wire, s)
        if req["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            from commerce_hub.modules.integrations.performance_sources import freeze_performance
            return freeze_performance(self, req, wire, release, s)
        if req["scenario"] in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}:
            from commerce_hub.modules.integrations.operations import freeze_operations

            return freeze_operations(self, req, wire, release, s)
        if req["scenario"] == "REPLENISHMENT":
            from commerce_hub.modules.integrations.replenishment_snapshots import freeze_replenishment

            return freeze_replenishment(self, req, wire, release, s)
        erp = self.settings.source_mode == "erp-readonly"
        if erp and not req["parameters"]["subjectOrderId"]:
            raise HubError("ERP_ORDER_REFERENCE_REQUIRED", 409)
        if not erp and req["asOf"] != self.settings.demo_business_asof:
            raise HubError("DEMO_ASOF_MISMATCH")
        facts = []
        subject = req["parameters"]["subjectOrderId"]
        if subject:
            rows = list(
                s.scalars(
                    select(FactRecord)
                    .where(
                        FactRecord.tenant_id == wire["tenantId"],
                        FactRecord.environment == wire["environment"],
                        FactRecord.source_system == (erp_system(self.settings) if erp else "SYNTHETIC"),
                        FactRecord.source_id == subject,
                    )
                    .order_by(FactRecord.observed_at.desc(), FactRecord.source_version.desc())
                )
            )
            if rows and any(r.store_id not in wire["storeIds"] for r in rows):
                raise HubError("ORDER_SCOPE_DENIED", 403)
            rows = [
                r
                for r in rows
                if parse_time(req["window"]["from"]) <= r.observed_at
                and (
                    r.observed_at <= parse_time(req["window"]["to"])
                    if erp
                    else r.observed_at < parse_time(req["window"]["to"])
                )
                and r.observed_at <= parse_time(req["asOf"])
            ]
            if rows:
                r = rows[0]
                if r.revoked:
                    raise HubError("SOURCE_REVOKED", 403)
                if erp and r.observed_at != parse_time(req["asOf"]):
                    raise HubError("ERP_CAPTURE_ASOF_MISMATCH", 409)
                facts.append(
                    {
                        "id": r.id,
                        "sourceId": r.source_id,
                        "sourceSystem": r.source_system,
                        "sourceVersion": r.source_version,
                        "storeId": r.store_id,
                        "contentHash": r.content_hash,
                        "payloadRef": r.payload_ref,
                        "observedAt": iso(r.observed_at),
                    }
                )
        docs = list(
            s.scalars(
                select(KnowledgeDocument)
                .where(
                    KnowledgeDocument.tenant_id == wire["tenantId"],
                    KnowledgeDocument.environment == wire["environment"],
                )
                .order_by(KnowledgeDocument.document_id, KnowledgeDocument.version)
            )
        )
        knowledge = [
            {
                "id": d.id,
                "documentId": d.document_id,
                "version": d.version,
                "metadata": d.metadata_json,
                "metadataHash": d.metadata_hash,
                "contentRef": d.content_ref,
                "contentHash": d.content_hash,
            }
            for d in docs
            if not erp and set(d.store_ids) & set(wire["storeIds"])
        ]
        if erp and not facts:
            raise HubError("ERP_CAPTURE_NOT_FOUND", 409)
        policy_release = (
            self.policy_release
            if not erp
            else {
                "id": "erp-no-approved-policy-v1",
                "metadataLimit": 100,
                "necessaryFragments": 8,
                "highRiskCategories": [],
                "requiredFamilies": self.policy_release["requiredFamilies"],
                "returnRule": None,
            }
        )
        manifest = {
            "scope": wire,
            "request": req,
            "sourceMode": self.settings.source_mode,
            "facts": facts,
            "knowledge": knowledge,
            "policyRelease": policy_release,
            "capabilityReleaseId": release,
        }
        return self.persist_manifest(manifest, req, wire, s)

    def persist_manifest(self, manifest, req, wire, s):
        policy_release = manifest["policyRelease"]
        h = digest(manifest)
        old = s.scalar(
            select(AnalysisSnapshot).where(
                AnalysisSnapshot.tenant_id == wire["tenantId"],
                AnalysisSnapshot.environment == wire["environment"],
                AnalysisSnapshot.manifest_hash == h,
            )
        )
        if old:
            return {"snapshotId": old.id, "manifestHash": old.manifest_hash}
        row = AnalysisSnapshot(
            id=new_id(),
            tenant_id=wire["tenantId"],
            environment=wire["environment"],
            scope_hash=wire["scopeHash"],
            input_hash=digest(req),
            manifest_json=manifest,
            manifest_hash=h,
            as_of=parse_time(req["asOf"]),
            policy_release_id=policy_release["id"],
        )
        s.add(row)
        s.flush()
        ref = {"snapshotId": row.id, "manifestHash": h}
        validate_contract("SnapshotRef", ref)
        return ref

    def read(self, ref, scope, session=None):
        if session is None:
            with self.db.uow() as s:
                return self.read(ref, scope, s)
        CurrentAccess(self.db).check(scope, session)
        row = session.get(AnalysisSnapshot, ref["snapshotId"])
        if (
            not row
            or row.scope_hash != scope["scopeHash"]
            or row.tenant_id != scope["tenantId"]
            or row.environment != scope["environment"]
        ):
            raise HubError("SNAPSHOT_DENIED", 403)
        if row.manifest_hash != ref["manifestHash"] or digest(row.manifest_json) != row.manifest_hash:
            raise HubError("SNAPSHOT_HASH_MISMATCH", 409)
        return json.loads(canonical(row.manifest_json))

    def read_fact(self, ref, scope, session=None):
        if session is None:
            with self.db.uow() as s:
                return self.read_fact(ref, scope, s)
        s = session
        CurrentAccess(self.db).check(scope, s)
        r = s.scalar(select(FactRecord).where(FactRecord.id == ref["id"]).with_for_update())
        if (
            not r
            or r.revoked
            or r.tenant_id != scope["tenantId"]
            or r.environment != scope["environment"]
            or r.store_id not in scope["storeIds"]
        ):
            raise HubError("FACT_ACCESS_DENIED", 403)
        if (
            r.content_hash != ref["contentHash"]
            or r.payload_ref != ref["payloadRef"]
            or r.source_version != ref["sourceVersion"]
            or r.source_system != ref["sourceSystem"]
            or r.source_id != ref["sourceId"]
        ):
            raise HubError("SOURCE_CHANGED", 409)
        payload = json.loads(self.store.read(ArtifactRef(r.payload_ref, r.content_hash)))
        if payload.get("schemaVersion") == "inventory-explorer-v1" and not set(
            payload.get("storeIds", []) + payload.get("catalogScopeStoreIds", [])
        ) <= set(scope["storeIds"]):
            raise HubError("INVENTORY_STORE_DENIED", 403)
        if payload.get("schemaVersion") == "operations-v1" and not set(
            payload.get("sharedStoreIds", [])
        ) <= set(scope["storeIds"]):
            raise HubError("OPERATIONS_SHARED_SCOPE_DENIED", 403)
        return payload
