"""Captures and frozen snapshots reuse FactRecord, identity and immutable artifacts."""
import json
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from commerce_hub.contracts.performance import validate_question
from commerce_hub.foundation.clock import canonical, digest, new_id, iso, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import FactRecord
from .adapters.data_platform.mapper import normalize

RESOURCES = {"CONTRIBUTION": "FINANCE_CONTRIBUTION", "ADS_OPERATIONS": "AD_ATTRIBUTION"}


def validate_owner(payload, wire):
    owner = payload.get("owner")
    if (not isinstance(owner, dict) or set(owner) != {"actorId", "tenantId", "environment", "scopeHash"}
            or not isinstance(payload.get("query"), dict) or not isinstance(payload["query"].get("storeId"), str)):
        raise HubError("PERFORMANCE_CAPTURE_DENIED", 403)
    if (owner["actorId"] != wire["actorId"] or owner["tenantId"] != wire["tenantId"]
            or owner["environment"] != wire["environment"] or owner["scopeHash"] != wire["scopeHash"]
            or payload["query"]["storeId"] not in wire["storeIds"]):
        raise HubError("PERFORMANCE_CAPTURE_DENIED", 403)


def read_capture(c, wire, ref, scenario=None, session=None):
    if session is None:
        with c.db.uow() as s:
            return read_capture(c, wire, ref, scenario, s)
    CurrentAccess(c.db).check(wire, session)
    row = session.get(FactRecord, ref["factRecordId"])
    if (not row or row.revoked or row.tenant_id != wire["tenantId"] or row.environment != wire["environment"]
            or row.store_id not in wire["storeIds"] or row.kind != "PERFORMANCE"):
        raise HubError("PERFORMANCE_CAPTURE_DENIED", 403)
    if row.content_hash != ref["contentHash"]:
        raise HubError("SOURCE_HASH_MISMATCH", 409)
    payload = json.loads(c.store.read(ArtifactRef(row.payload_ref, row.content_hash)))
    if (not isinstance(payload, dict) or payload.get("schemaVersion") != "performance-source/1" or payload.get("resource") not in RESOURCES.values()
            or not isinstance(payload.get("owner"), dict) or not isinstance(payload.get("query"), dict)
            or payload.get("sourceMode") not in ("fixture", "erp-readonly")):

        raise HubError("PERFORMANCE_CAPTURE_DENIED", 403)
    validate_owner(payload, wire)
    if payload["sourceMode"] != c.settings.performance_source_mode:
        raise HubError("ANALYSIS_MODE_MISMATCH", 409)
    if scenario and payload["resource"] != RESOURCES[scenario]:
        raise HubError("SCENARIO_MISMATCH", 409)
    if payload["sourceMode"] == "erp-readonly":
        from .adapters.teaching_erp.operations import load_operations_profile
        if digest(load_operations_profile()) != payload["mappingHash"]:
            raise HubError("ERP_MAPPING_CHANGED", 403)
    return row, payload


def publish_capture(c, scope, scenario, query, bundle, *, source_mode, connection=None, mapping_hash=None,
                    source_version="fixture-v1", source_issues=None):
    wire = scope.to_wire()
    CurrentAccess(c.db).check(wire)
    if source_mode != c.settings.performance_source_mode:
        raise HubError("PERFORMANCE_SOURCE_MODE_MISMATCH", 409)
    bundle = normalize(RESOURCES[scenario], bundle, query)
    payload = {"schemaVersion": "performance-source/1", "resource": RESOURCES[scenario], "query": query,
               "owner": {k: wire[k] for k in ("actorId", "tenantId", "environment", "scopeHash")},
               "sourceMode": source_mode, "datasetKind": "SYNTHETIC" if source_mode == "fixture" else "USER_MAINTAINED",
               "connectionId": connection, "mappingHash": mapping_hash, "sourceVersion": source_version,
               "bundle": bundle, "sourceIssues": source_issues or []}
    raw = canonical(payload).encode()
    if len(raw) > 16 * 1024 * 1024:
        raise HubError("PERFORMANCE_BUNDLE_SIZE_LIMIT", 409)
    artifact = c.store.put_immutable(raw)
    sid = "performance:" + digest([wire["actorId"], scenario, query])[:48]
    system = "SYNTHETIC_PERFORMANCE" if source_mode == "fixture" else connection + "_PERFORMANCE"
    with c.db.uow() as s:
        CurrentAccess(c.db).check(wire, s)
        row = s.scalar(select(FactRecord).where(FactRecord.tenant_id == wire["tenantId"],
            FactRecord.environment == wire["environment"], FactRecord.source_system == system,
            FactRecord.source_id == sid, FactRecord.content_hash == artifact.content_hash))
        if row is not None and row.revoked:
            raise HubError("SOURCE_REVOKED", 403)
        if row is None:
            row = FactRecord(id=new_id(), tenant_id=wire["tenantId"], environment=wire["environment"],
                store_id=query["storeId"], kind="PERFORMANCE", source_system=system, source_id=sid, source_version=digest([source_version, artifact.content_hash]),
                observed_at=utcnow(), content_hash=artifact.content_hash, payload_ref=artifact.path, revoked=False)
            try:
                with s.begin_nested():
                    s.add(row)
                    s.flush()
            except IntegrityError:
                row = s.scalar(select(FactRecord).where(FactRecord.tenant_id == wire["tenantId"],
                    FactRecord.environment == wire["environment"], FactRecord.source_system == system,
                    FactRecord.source_id == sid, FactRecord.content_hash == artifact.content_hash).with_for_update())
                if row is None or row.revoked:
                    raise HubError("CAPTURE_PUBLICATION_CONFLICT", 409) from None
        return {"captureRef": {"factRecordId": row.id, "contentHash": row.content_hash}, "query": query,
                "resource": RESOURCES[scenario], "sourceMode": source_mode, "datasetKind": payload["datasetKind"],
                "connectionId": connection, "mappingHash": mapping_hash, "capturedAt": iso(row.observed_at),
                "coverage": bundle["current"]["coverage"], "gapCount": len(payload["sourceIssues"])}


def analysis_request(c, scope, scenario, command):
    _, payload = read_capture(c, scope.to_wire(), command.captureRef.model_dump(), scenario)
    query = payload["query"]
    validate_question(scenario, query, command)
    parameters = {"storeId": query["storeId"], "questionKind": command.questionKind,
                  "question": command.question.strip() or ("生成利润贡献报表" if scenario == "CONTRIBUTION" else "生成广告投放报表"),
                  "language": "zh-CN", "captureRef": command.captureRef.model_dump(),
                  "comparisonWindow": query["comparisonWindow"]}
    if scenario == "CONTRIBUTION":
        parameters.update(includeAdvertising=query["includeAdvertising"], groupBy="STORE")
    else:
        parameters.update(funnelBasis="AD_ATTRIBUTION", campaignId=query["campaignId"],
                          attributionWindowDays=query["attributionWindowDays"])
    return {"scenario": scenario, **{k: query[k] for k in ("window", "asOf", "currency", "businessTimezone")},
            "skuIds": [], "parameters": parameters}


def freeze_performance(service, req, wire, release, session):
    from types import SimpleNamespace
    c = SimpleNamespace(db=service.db, store=service.store, settings=service.settings)
    row, payload = read_capture(c, wire, req["parameters"]["captureRef"], req["scenario"], session)
    q = payload["query"]
    if (any(req[k] != q[k] for k in ("window", "asOf", "currency", "businessTimezone"))
            or req["parameters"]["storeId"] != q["storeId"]
            or req["parameters"]["comparisonWindow"] != q["comparisonWindow"]):
        raise HubError("CAPTURE_REQUEST_MISMATCH", 409)
    specific = ("includeAdvertising",) if req["scenario"] == "CONTRIBUTION" else ("campaignId", "attributionWindowDays")
    if any(req["parameters"].get(k) != q.get(k) for k in specific):
        raise HubError("CAPTURE_REQUEST_MISMATCH", 409)
    from commerce_hub.modules.domain.prepared import contract_set_hash
    from commerce_hub.modules.intelligence.context.performance import prompt_set_hash
    manifest = {"aiPromptSetHash": prompt_set_hash(), "contractSetHash": contract_set_hash(), "scope": wire, "request": req, "sourceMode": payload["sourceMode"], "knowledge": [],
                "facts": [{"id": row.id, "sourceId": row.source_id, "sourceSystem": row.source_system,
                    "sourceVersion": row.source_version, "storeId": row.store_id, "contentHash": row.content_hash,
                    "payloadRef": row.payload_ref, "observedAt": iso(row.observed_at)}],
                "policyRelease": {"id": "performance-rules/1"}, "capabilityReleaseId": release}
    return service.persist_manifest(manifest, req, wire, session)


async def guard_manifest(c, manifest):
    req, wire = manifest["request"], manifest["scope"]
    read_capture(c, wire, req["parameters"]["captureRef"], req["scenario"])
    # Recheck identity/shops only; never reacquire historical business batches.
    if manifest["sourceMode"] == "erp-readonly":
        from .adapters.data_platform.client import PerformanceClient
        from .adapters.teaching_erp.operations import load_operations_profile, authorize_profile
        profile = load_operations_profile()
        async with PerformanceClient(c.settings) as client:
            authorize_profile(profile, wire, await client.me(), await client.page("store-authorizations"),
                              req["parameters"]["storeId"])
    CurrentAccess(c.db).check(wire)
