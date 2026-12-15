"""Private immutable per-store inventory explorer snapshots and current-source guards."""

from commerce_hub.modules.integrations.erp_connection import erp_system

import copy
import json
from contextlib import nullcontext
from sqlalchemy import select
from commerce_hub.contracts.inventory import validate_inventory_bundle
from commerce_hub.foundation.clock import canonical, digest, new_id, parse_time
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import FactRecord


def selected_stores(c, scope, requested=None, session=None):
    wire = scope.to_wire()
    CurrentAccess(c.db).check(wire, session)
    if c.settings.operations_source_mode == "erp-readonly":
        from .adapters.teaching_erp.operations import load_operations_profile

        p = load_operations_profile()
        if (
            p.get("actorId") != scope.actor_id
            or p.get("tenantId") != scope.tenant_id
            or p.get("environment") != scope.environment
        ):
            raise HubError("INVENTORY_STORE_DENIED", 403)
        allowed = [s["localStoreId"] for s in p["stores"] if s["localStoreId"] in scope.store_ids]
    else:
        allowed = list(scope.store_ids)
    ids = list(dict.fromkeys(requested or allowed))
    if not ids and not requested:
        return []
    if not ids or not set(ids) <= set(allowed):
        raise HubError("INVENTORY_STORE_DENIED", 403)
    return ids


def publish_inventory(c, scope, bundle, session=None):
    value = validate_inventory_bundle(bundle)
    wire = scope.to_wire()
    CurrentAccess(c.db).check(wire, session)
    if (
        value["tenantId"] != wire["tenantId"]
        or value["environment"] != wire["environment"]
        or len(value["storeIds"]) != 1
        or not set(value["storeIds"] + value["catalogScopeStoreIds"]) <= set(wire["storeIds"])
    ):
        raise HubError("INVENTORY_STORE_DENIED", 403)
    if value["sourceMode"] == "erp-readonly":
        from .adapters.teaching_erp.operations import load_operations_profile

        p = load_operations_profile()
        if (
            value.get("mappingHash") != digest(p)
            or p.get("actorId") != scope.actor_id
            or p.get("tenantId") != scope.tenant_id
            or p.get("environment") != scope.environment
        ):
            raise HubError("INVENTORY_MAPPING_CHANGED", 409)
    artifact = c.store.put_immutable(canonical(value).encode())
    sid = value["storeIds"][0]
    system = (
        erp_system(c.settings, "PRODUCT_INVENTORY")
        if value["sourceMode"] == "erp-readonly"
        else "SYNTHETIC_PRODUCT_INVENTORY"
    )
    with (nullcontext(session) if session is not None else c.db.uow()) as session:
        CurrentAccess(c.db).check(wire, session)
        existing = session.scalar(
            select(FactRecord).where(
                FactRecord.tenant_id == scope.tenant_id,
                FactRecord.environment == scope.environment,
                FactRecord.source_system == system,
                FactRecord.source_id == "inventory:" + sid,
                FactRecord.source_version == artifact.content_hash,
            )
        )
        if existing and existing.revoked:
            raise HubError("SOURCE_REVOKED", 403)
        if not existing:
            session.add(
                FactRecord(
                    id=new_id(),
                    tenant_id=scope.tenant_id,
                    environment=scope.environment,
                    store_id=sid,
                    source_system=system,
                    source_id="inventory:" + sid,
                    source_version=artifact.content_hash,
                    kind="PRODUCT_INVENTORY",
                    payload_ref=artifact.path,
                    content_hash=artifact.content_hash,
                    observed_at=parse_time(value["capturedAt"]),
                )
            )
    return {
        "storeId": sid,
        "version": artifact.content_hash,
        "stockObservedAt": value["stockObservedAt"],
        "capturedAt": value["capturedAt"],
        "normalization": value.get("normalization"),
        "url": "/api/v1/replenishment/inventory/snapshots/" + artifact.content_hash,
    }


def fixture_bundle(scope, ids):
    value = json.loads((ROOT / "fixtures/inventory/demo.json").read_text("utf8"))
    value["tenantId"] = scope.tenant_id
    value["environment"] = scope.environment
    actual = set(value["storeIds"]) & set(ids)
    if not actual:
        raise HubError("INVENTORY_CAPTURE_REQUIRED", 409)
    value["storeIds"] = sorted(actual)
    value["catalogScopeStoreIds"] = []
    value["storeNames"] = {k: v for k, v in value.get("storeNames", {}).items() if k in actual}
    for group in value["resources"].values():
        group["records"] = [r for r in group["records"] if not r.get("storeId") or r["storeId"] in actual]
    return validate_inventory_bundle(value)


def load_bundles(c, scope, ids, start=None, end=None, session=None):
    selected_stores(c, scope, ids, session)
    if c.settings.operations_source_mode == "fixture":
        return [fixture_bundle(scope, ids)], []
    values = []
    refs = []
    from contextlib import nullcontext

    with (nullcontext(session) if session is not None else c.db.uow()) as session:
        for sid in ids:
            query = (
                select(FactRecord)
                .where(
                    FactRecord.tenant_id == scope.tenant_id,
                    FactRecord.environment == scope.environment,
                    FactRecord.store_id == sid,
                    FactRecord.source_system == erp_system(c.settings, "PRODUCT_INVENTORY"),
                    FactRecord.source_id == "inventory:" + sid,
                )
                .order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())
            )
            row, value, latest = None, None, None
            for candidate in session.scalars(query):
                raw = json.loads(c.store.read(ArtifactRef(candidate.payload_ref, candidate.content_hash)))
                if latest is None:
                    latest = validate_inventory_bundle(raw)
                    if candidate.revoked:
                        raise HubError("SOURCE_REVOKED", 403)
                    if latest["storeIds"] != [sid] or not set(latest["catalogScopeStoreIds"]) <= set(scope.store_ids):
                        raise HubError("INVENTORY_STORE_DENIED", 403)
                    from .adapters.teaching_erp.operations import load_operations_profile
                    if latest.get("mappingHash") != digest(load_operations_profile()):
                        raise HubError("INVENTORY_MAPPING_CHANGED", 409)
                if start and raw["salesWindow"] != {"fromDate": start, "toDate": end}:
                    continue
                if candidate.revoked:
                    raise HubError("SOURCE_REVOKED", 403)
                value = validate_inventory_bundle(raw)
                if value.get("mappingHash") != latest.get("mappingHash"):
                    raise HubError("INVENTORY_MAPPING_CHANGED", 409)
                if value["storeIds"] != [sid] or not set(value["catalogScopeStoreIds"]) <= set(scope.store_ids):
                    raise HubError("INVENTORY_STORE_DENIED", 403)
                row = candidate
                break
            if latest is None:
                raise HubError("INVENTORY_CAPTURE_REQUIRED", 409)
            if row is None:
                raise HubError("INVENTORY_WINDOW_CAPTURE_REQUIRED", 409)
            values.append(value)
            refs.append(
                {
                    "id": row.id,
                    "sourceId": row.source_id,
                    "sourceSystem": row.source_system,
                    "sourceVersion": row.source_version,
                    "contentHash": row.content_hash,
                    "payloadRef": row.payload_ref,
                    "observedAt": value["capturedAt"],
                    "storeId": sid,
                    "version": row.content_hash,
                    "stockObservedAt": value["stockObservedAt"],
                    "capturedAt": value["capturedAt"],
                    "url": "/api/v1/replenishment/inventory/snapshots/" + row.content_hash,
                }
            )
    return values, refs


async def verify_inventory_origin(c, scope, values, client=None):
    CurrentAccess(c.db).check(scope.to_wire())
    if c.settings.operations_source_mode != "erp-readonly":
        return
    from .adapters.teaching_erp.operations import OperationsClient, load_operations_profile, authorize_profile

    p = load_operations_profile()
    ids = set()
    for value in values:
        if value.get("mappingHash") != digest(p):
            raise HubError("INVENTORY_MAPPING_CHANGED", 409)
        ids.update(value["storeIds"])
        ids.update(value["catalogScopeStoreIds"])

    async def verify(client):
        me = await client.me()
        shops = await client.page("store-authorizations")
        if any(
            value.get("catalogScopeStoreIds") and value.get("catalogScopeMode", "TENANT") == "TENANT"
            for value in values
        ) and {r["id"] for r in shops if r.get("tenant_id") == p["sourceTenantId"]} != {
            r["erpStoreId"] for r in p["stores"]
        }:
            raise HubError("INVENTORY_CATALOG_SCOPE_DENIED", 403)
        for sid in sorted(ids):
            authorize_profile(p, scope.to_wire(), me, shops, sid)

    if client is None:
        async with OperationsClient(c.settings) as fresh:
            await verify(fresh)
    else:
        # Fresh identity at publication, sharing the original call/time budget.
        await client._authenticate()
        await verify(client)
    CurrentAccess(c.db).check(scope.to_wire())


def combine_bundles(values):
    result = copy.deepcopy(values[0])
    result["storeIds"] = sorted({s for v in values for s in v["storeIds"]})
    result["storeNames"] = {s: n for v in values for s, n in v.get("storeNames", {}).items()}
    result["catalogScopeStoreIds"] = sorted({s for v in values for s in v["catalogScopeStoreIds"]})
    result["stockObservedAt"] = min(v["stockObservedAt"] for v in values)
    result["capturedAt"] = max(v["capturedAt"] for v in values)
    result["manualCompletions"] = {k: row for v in values for k, row in v.get("manualCompletions", {}).items()}
    result["completionRefs"] = [r for v in values for r in v.get("completionRefs", [])]
    result["attributionIssues"] = [r for v in values for r in v.get("attributionIssues", [])]
    result["attributionRefs"] = [r for v in values for r in v.get("attributionRefs", [])]
    result["stockObservationRange"] = {
        "from": min(v["stockObservedAt"] for v in values),
        "to": max(v["stockObservedAt"] for v in values),
    }
    result["storeContexts"] = {
        sid: {
            **{k: v.get(k) for k in ("stockObservedAt", "capturedAt", "salesWindow")},
            "normalization": v.get("normalization"),
            "resources": {
                n: {k: g.get(k) for k in ("status", "coverage", "reason")} for n, g in v["resources"].items()
            },
        }
        for v in values
        for sid in v["storeIds"]
    }
    for name in result["resources"]:
        groups = [
            v["resources"].get(
                name,
                {"status": "UNAVAILABLE", "coverage": "PARTIAL", "records": [], "reason": "RESOURCE_MISSING"},
            )
            for v in values
        ]
        records = {canonical(row): row for g in groups for row in g["records"]}
        result["resources"][name] = {
            "status": "AVAILABLE" if any(g["status"] == "AVAILABLE" for g in groups) else "UNAVAILABLE",
            "coverage": "COMPLETE"
            if all(g["status"] == "AVAILABLE" and g["coverage"] == "COMPLETE" for g in groups)
            else "PARTIAL",
            "reason": "; ".join(dict.fromkeys(g["reason"] for g in groups if g.get("reason"))) or None,
            "records": list(records.values()),
        }
    return result


def bundle_version(bundle, refs):
    return next((r.get("version", r.get("sourceVersion")) for r in refs if r["storeId"] == bundle["storeIds"][0]), digest(bundle))


def completed_bundles(c, scope, values, refs, session=None):
    from .data_completion import with_completions
    from .replenishment_attribution import apply_attributions

    return [with_completions(c, scope, apply_attributions(c, scope, b, session), bundle_version(b, refs), session) for b in values]
