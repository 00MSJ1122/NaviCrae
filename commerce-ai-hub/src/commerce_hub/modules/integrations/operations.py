from commerce_hub.modules.integrations.erp_connection import erp_system, dataset_kind, approved_profile
import json
from contextlib import nullcontext
from sqlalchemy import select
from commerce_hub.contracts.operations import validate_bundle, as_time
from commerce_hub.foundation.clock import canonical, new_id, iso, parse_time, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import FactRecord


def validate_local_mapping(value, wire):
    if value["sourceMode"] != "erp-readonly":
        return
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile

    profile = load_operations_profile()
    if (
        value.get("mappingHash") != digest(profile)
        or not approved_profile(profile)
        or profile.get("actorId") != wire["actorId"]
        or profile.get("tenantId") != wire["tenantId"]
        or profile.get("environment") != wire["environment"]
        or len([p for p in profile.get("stores", []) if p.get("localStoreId") == value["storeId"]]) != 1
    ):
        raise HubError("OPERATIONS_MAPPING_CHANGED", 409)


def publish_operations(c, scope, bundle, session=None):
    value = validate_bundle(bundle)
    wire = scope.to_wire() if hasattr(scope, "to_wire") else scope
    CurrentAccess(c.db).check(wire, session)
    if (
        value["tenantId"] != wire["tenantId"]
        or value["environment"] != wire["environment"]
        or value["storeId"] not in wire["storeIds"]
    ):
        raise HubError("OPERATIONS_STORE_DENIED", 403)
    if not set(value.get("sharedStoreIds", [])) <= set(wire["storeIds"]):
        raise HubError("OPERATIONS_SHARED_SCOPE_DENIED", 403)
    validate_local_mapping(value, wire)
    source = "SYNTHETIC_OPERATIONS" if value["sourceMode"] == "fixture" else erp_system(c.settings, "OPERATIONS")
    artifact = c.store.put_immutable(canonical(value).encode())
    sid = "operations:" + value["storeId"]
    with (nullcontext(session) if session is not None else c.db.uow()) as s:
        CurrentAccess(c.db).check(wire, s)
        row = s.scalar(
            select(FactRecord).where(
                FactRecord.tenant_id == wire["tenantId"],
                FactRecord.environment == wire["environment"],
                FactRecord.source_system == source,
                FactRecord.source_id == sid,
                FactRecord.source_version == artifact.content_hash,
            )
        )
        if row and row.revoked:
            raise HubError("SOURCE_REVOKED", 403)
        if row is None:
            row = FactRecord(
                id=new_id(),
                tenant_id=wire["tenantId"],
                environment=wire["environment"],
                store_id=value["storeId"],
                source_system=source,
                source_id=sid,
                source_version=artifact.content_hash,
                kind="OPERATIONS",
                payload_ref=artifact.path,
                content_hash=artifact.content_hash,
                observed_at=parse_time(value["capturedAt"]),
            )
            s.add(row)
    return {
        "sourceId": sid,
        "sourceVersion": artifact.content_hash,
        "storeId": value["storeId"],
        "dataAsOf": value["dataAsOf"],
    }


def freeze_operations(service, req, wire, release, s):
    store_id = req["parameters"]["storeId"]
    if store_id not in wire["storeIds"]:
        raise HubError("OPERATIONS_STORE_DENIED", 403)
    mode = service.settings.operations_source_mode
    source = "SYNTHETIC_OPERATIONS" if mode == "fixture" else erp_system(service.settings, "OPERATIONS")
    row = s.scalar(
        select(FactRecord)
        .where(
            FactRecord.tenant_id == wire["tenantId"],
            FactRecord.environment == wire["environment"],
            FactRecord.store_id == store_id,
            FactRecord.source_system == source,
            FactRecord.source_id == "operations:" + store_id,
        )
        .order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())
    )
    if not row:
        raise HubError("OPERATIONS_CAPTURE_REQUIRED", 409)
    if row.revoked:
        raise HubError("SOURCE_REVOKED", 403)
    body = validate_bundle(json.loads(service.store.read(ArtifactRef(row.payload_ref, row.content_hash))))
    validate_local_mapping(body, wire)
    if not set(body.get("sharedStoreIds", [])) <= set(wire["storeIds"]):
        raise HubError("OPERATIONS_SHARED_SCOPE_DENIED", 403)
    if as_time(body["dataAsOf"]) > as_time(req["asOf"]):
        raise HubError("SOURCE_TIME_AFTER_ASOF", 409)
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
    manifest = {
        "scope": wire,
        "request": req,
        "sourceMode": mode,
        "dataAsOf": body["dataAsOf"],
        "facts": [ref],
        "knowledge": [],
        "policyRelease": {"id": "operations-rules-v1"},
        "capabilityReleaseId": release,
    }
    return service.persist_manifest(manifest, req, wire, s)


def evidence_projection(bundle):
    return {
        "kind": "OPERATIONS_SOURCE_SUMMARY",
        "queryWindow": bundle.get("queryWindow"),
        "storeId": bundle["storeId"],
        "dataAsOf": bundle["dataAsOf"],
        "capturedAt": bundle["capturedAt"],
        "datasetKind": bundle["datasetKind"],
        "projectionNotice": "Only structured coverage and row counts; full authorized source is available through the evidence endpoint.",
        "resources": {
            k: {
                "status": v["status"],
                "coverage": v["coverage"],
                "count": len(v["records"]),
                "reason": v.get("reason"),
            }
            for k, v in sorted(bundle["resources"].items())
        },
    }
