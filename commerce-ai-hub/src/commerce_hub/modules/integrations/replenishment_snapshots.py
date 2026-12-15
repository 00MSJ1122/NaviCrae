from commerce_hub.modules.integrations.erp_connection import erp_system, dataset_kind, approved_profile
import json
from sqlalchemy import select
from commerce_hub.foundation.paths import ROOT
from commerce_hub.foundation.clock import canonical, new_id, parse_time, iso
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord


def freeze_replenishment(service, req, wire, release, s):
    CurrentAccess(service.db).check(wire, s)
    if req["parameters"].get("inventoryContext"):
        from .scoped_replenishment import freeze_scoped

        return freeze_scoped(service, req, wire, release, s)
    if service.settings.operations_source_mode == "erp-readonly" and service.settings.replenishment_source_mode == "erp-readonly":
        raise HubError("INVENTORY_CONTEXT_REQUIRED", 409)
    # Synthetic inventory belongs to one explicit demo tenant/store, never to every logged-in user.
    if wire["tenantId"] != "DEMO_TA" or wire["environment"] != "sandbox" or "SA" not in wire["storeIds"]:
        raise HubError("SKU_SCOPE_DENIED", 403)
    source_mode = service.settings.replenishment_source_mode
    sku = req["skuIds"][0]
    if source_mode == "fixture":
        raw = json.loads((ROOT / "fixtures/replenishment/skus.json").read_text("utf8"))
        items = [x for x in raw["skus"] if x["sku"] == sku]
        if len(items) != 1:
            raise HubError("SKU_NOT_FOUND", 404)
        body = canonical(items[0]).encode()
        artifact = service.store.put_immutable(body)
        observed = parse_time(raw["asOf"])
        if observed > parse_time(req["asOf"]):
            raise HubError("SOURCE_TIME_AFTER_ASOF", 409)
        row = s.scalar(
            select(FactRecord).where(
                FactRecord.tenant_id == wire["tenantId"],
                FactRecord.environment == wire["environment"],
                FactRecord.source_system == "SYNTHETIC_RP",
                FactRecord.source_id == sku,
                FactRecord.source_version == artifact.content_hash,
            )
        )
        if row is None:
            row = FactRecord(
                id=new_id(),
                tenant_id=wire["tenantId"],
                environment=wire["environment"],
                store_id="SA",
                source_system="SYNTHETIC_RP",
                source_id=sku,
                source_version=artifact.content_hash,
                kind="SKU",
                payload_ref=artifact.path,
                content_hash=artifact.content_hash,
                observed_at=observed,
            )
            s.add(row)
            s.flush()
    else:
        row = s.scalar(
            select(FactRecord)
            .where(
                FactRecord.tenant_id == wire["tenantId"],
                FactRecord.environment == wire["environment"],
                FactRecord.store_id == "SA",
                FactRecord.source_system == erp_system(service.settings, "SKU"),
                FactRecord.source_id == sku,
            )
            .order_by(FactRecord.observed_at.desc())
        )
        if not row:
            raise HubError("ERP_SKU_CAPTURE_REQUIRED", 409)
    payload = json.loads(service.store.read_named(row.payload_ref))
    from commerce_hub.modules.domain.replenishment_inputs import INPUT_POLICY_VERSION

    if source_mode == "erp-readonly" and payload.get("inputPolicyVersion") != INPUT_POLICY_VERSION:
        raise HubError("ERP_SKU_CAPTURE_REQUIRED", 409)
    if source_mode == "erp-readonly":
        from commerce_hub.modules.domain.data_quality import freshness

        if freshness(iso(row.observed_at), service.settings.replenishment_max_age_minutes)["status"] != "FRESH":
            raise HubError("SOURCE_STALE", 409)
    data_asof = raw["asOf"] if source_mode == "fixture" else payload["dataAsOf"]
    if parse_time(data_asof) > parse_time(req["asOf"]):
        raise HubError("SOURCE_TIME_AFTER_ASOF", 409)
    if row.revoked:
        raise HubError("SOURCE_REVOKED", 403)
    ref = {
        "id": row.id,
        "sourceId": row.source_id,
        "sourceSystem": row.source_system,
        "sourceVersion": row.source_version,
        "storeId": row.store_id,
        "contentHash": row.content_hash,
        "payloadRef": row.payload_ref,
        "observedAt": iso(row.observed_at),
    }
    source_refs = [ref]
    if req["parameters"].get("manualInputs"):
        from commerce_hub.modules.integrations.replenishment_manual import freeze_manual_inputs

        ref = freeze_manual_inputs(service, req, wire, payload, ref, s)
    manifest = {
        "scope": wire,
        "request": req,
        "sourceMode": source_mode,
        "facts": [ref],
        "sourceFacts": source_refs,
        "dataAsOf": data_asof,
        "capturedAt": iso(row.observed_at),
        "knowledge": [],
        "policyRelease": {"id": "rp-rules-v1"},
        "capabilityReleaseId": release,
    }
    return service.persist_manifest(manifest, req, wire, s)


def guard_current(service, manifest, s):
    """Compare frozen identity to the latest published version in the same scope."""
    from commerce_hub.modules.domain.replenishment_inputs import INPUT_POLICY_VERSION

    for fact in manifest["facts"]:
        service.read_fact(fact, manifest["scope"], s)
    if manifest.get("inventoryContext"):
        from .scoped_replenishment import guard_scoped

        guard_scoped(service, manifest, s)
        return
    if (
        manifest["request"]["scenario"] == "REPLENISHMENT"
        and service.settings.operations_source_mode == "erp-readonly"
        and service.settings.replenishment_source_mode == "erp-readonly"
    ):
        raise HubError("INVENTORY_CONTEXT_REQUIRED", 409)
    for ref in manifest.get("sourceFacts", manifest["facts"]):
        payload = service.read_fact(ref, manifest["scope"], s)
        if ref["sourceSystem"] == erp_system(service.settings, "SKU") and payload.get("inputPolicyVersion") != INPUT_POLICY_VERSION:
            raise HubError("ERP_SKU_CAPTURE_REQUIRED", 409)
        if ref["sourceSystem"] == erp_system(service.settings, "SKU"):
            from commerce_hub.modules.domain.data_quality import freshness

            if freshness(ref["observedAt"], service.settings.replenishment_max_age_minutes)["status"] != "FRESH":
                raise HubError("SOURCE_STALE", 409)
        latest = s.scalar(
            select(FactRecord)
            .where(
                FactRecord.tenant_id == manifest["scope"]["tenantId"],
                FactRecord.environment == manifest["scope"]["environment"],
                FactRecord.store_id == ref["storeId"],
                FactRecord.source_system == ref["sourceSystem"],
                FactRecord.source_id == ref["sourceId"],
            )
            .order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())
        )
        if (
            not latest
            or latest.revoked
            or latest.content_hash != ref["contentHash"]
            or latest.source_version != ref["sourceVersion"]
        ):
            raise HubError("SOURCE_CHANGED", 409)
        if ref["sourceSystem"] == "SYNTHETIC_RP":
            raw = json.loads((ROOT / "fixtures/replenishment/skus.json").read_text("utf8"))
            current = [x for x in raw["skus"] if x["sku"] == ref["sourceId"]]
            from commerce_hub.foundation.clock import digest

            if (
                len(current) != 1
                or digest(current[0]) != ref["contentHash"]
                or raw["asOf"] != manifest.get("dataAsOf")
            ):
                raise HubError("SOURCE_CHANGED", 409)
