"""Freeze the same SKU/store/warehouse calculation used by inventory explorer."""

import copy
from sqlalchemy import select
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.contracts.inventory import InventoryQuery
from commerce_hub.foundation.clock import canonical, digest, new_id, parse_time, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.domain.data_quality import row_fact, freshness
from commerce_hub.modules.domain.inventory.query import query_inventory
from commerce_hub.modules.domain.replenishment_inputs import INPUT_POLICY_VERSION
from .data_completion import fact_ref
from .inventory import load_bundles, bundle_version, completed_bundles


def scope_from_wire(wire):
    return AuthorizedScope(
        wire["actorId"],
        wire["tenantId"],
        wire["environment"],
        tuple(wire["storeIds"]),
        wire["authorizationEpoch"],
    )


def scoped_row(bundle, context, sku):
    query = InventoryQuery(
        dateFrom=context["dateFrom"],
        dateTo=context["dateTo"],
        storeIds=[context["storeId"]],
        warehouseIds=[context["warehouseId"]],
        skus=[sku],
        safetyDays=context["safetyDays"],
    )
    rows = query_inventory(bundle, query.model_dump())["rows"]
    matches = [
        r for r in rows if r["storeId"] == context["storeId"] and r["warehouseId"] == context["warehouseId"]
    ]
    if len(matches) != 1:
        raise HubError("INVENTORY_ATTRIBUTION_REQUIRED", 409)
    return matches[0]


def projection(row):
    fact = row_fact(row)
    return {
        **{k: v for k, v in fact.items() if k != "manualInputAudit"},
        "qualityBlocked": "QUALITY_BLOCKED" in row["riskCodes"],
    }


def context_completion_hash(bundle, context, sku):
    from commerce_hub.modules.domain.data_quality import scope_key

    return digest(
        bundle.get("manualCompletions", {}).get(
            scope_key(sku, context["storeId"], context["warehouseId"]), {}
        )
    )


def freeze_scoped(service, req, wire, release, session):
    context = req["parameters"]["inventoryContext"]
    if "safetyDays" not in context:
        raise HubError("MANUAL_INPUTS_REQUIRED", 409, fields=["safetyDays"])
    scope = scope_from_wire(wire)
    values, refs = load_bundles(
        service, scope, [context["storeId"]], context["dateFrom"], context["dateTo"], session
    )
    bundle = values[0]
    version = bundle_version(bundle, refs)
    if version != context["sourceVersion"]:
        raise HubError("SOURCE_CHANGED", 409)
    if (
        bundle["sourceMode"] == "erp-readonly"
        and freshness(bundle["capturedAt"], service.settings.replenishment_max_age_minutes)["status"]
        != "FRESH"
    ):
        raise HubError("SOURCE_STALE", 409)
    if not refs:
        artifact = service.store.put_immutable(canonical(bundle).encode())
        row = session.scalar(
            select(FactRecord).where(
                FactRecord.tenant_id == wire["tenantId"],
                FactRecord.environment == wire["environment"],
                FactRecord.source_system == "SYNTHETIC_PRODUCT_INVENTORY",
                FactRecord.source_id == "inventory:" + context["storeId"],
                FactRecord.source_version == version,
            )
        )
        if row is None:
            row = FactRecord(
                id=new_id(),
                tenant_id=wire["tenantId"],
                environment=wire["environment"],
                store_id=context["storeId"],
                source_system="SYNTHETIC_PRODUCT_INVENTORY",
                source_id="inventory:" + context["storeId"],
                source_version=version,
                kind="PRODUCT_INVENTORY",
                payload_ref=artifact.path,
                content_hash=artifact.content_hash,
                observed_at=parse_time(bundle["capturedAt"]),
            )
            session.add(row)
            session.flush()
        if row.revoked:
            raise HubError("SOURCE_REVOKED", 403)
        refs = [fact_ref(row)]
    enriched = completed_bundles(service, scope, values, refs, session)[0]
    row = scoped_row(enriched, context, req["skuIds"][0])
    payload = projection(row)
    payload.update(
        {
            "manualInputAudit": row.get("manualInputAudit"),
            "inputPolicyVersion": INPUT_POLICY_VERSION,
            "dataAsOf": bundle["stockObservedAt"],
            "capturedAt": bundle["capturedAt"],
            "inventoryContext": context,
            "defect": {"inspected": row.get("inspected"), "defective": row.get("defective")},
            "quality": {},
            "stockoutDate": row["metrics"]["stockoutDate"]["value"],
            "suggestedPurchaseDate": row["metrics"]["suggestedOrderDate"]["value"],
        }
    )
    # Original source and version-bound human facts remain separately verifiable.
    artifact = service.store.put_immutable(canonical(payload).encode())
    derived = session.scalar(
        select(FactRecord).where(
            FactRecord.tenant_id == wire["tenantId"],
            FactRecord.environment == wire["environment"],
            FactRecord.source_system == "SCOPED_RP_SKU",
            FactRecord.source_id == req["skuIds"][0],
            FactRecord.source_version == artifact.content_hash,
        )
    )
    if derived is None:
        derived = FactRecord(
            id=new_id(),
            tenant_id=wire["tenantId"],
            environment=wire["environment"],
            store_id=context["storeId"],
            source_system="SCOPED_RP_SKU",
            source_id=req["skuIds"][0],
            source_version=artifact.content_hash,
            kind="SKU",
            payload_ref=artifact.path,
            content_hash=artifact.content_hash,
            observed_at=utcnow(),
        )
        session.add(derived)
        session.flush()
    if derived.revoked:
        raise HubError("SOURCE_REVOKED", 403)
    manifest = {
        "scope": wire,
        "request": req,
        "sourceMode": bundle["sourceMode"],
        "facts": [fact_ref(derived)],
        "sourceFacts": refs,
        "completionRefs": enriched.get("completionRefs", []),
        "completionHash": context_completion_hash(enriched, context, req["skuIds"][0]),
        "attributionHash": enriched.get("attributionHash"),
        "attributionRefs": enriched.get("attributionRefs", []),
        "inventoryContext": context,
        "displayContext": {"productName": row.get("productName"), "storeName": row.get("storeName"), "warehouseName": row.get("warehouseName"), "salesNote": row.get("salesNote")},
        "capturedAt": bundle["capturedAt"],
        "dataAsOf": bundle["stockObservedAt"],
        "knowledge": [],
        "policyRelease": {"id": "rp-rules-v1"},
        "capabilityReleaseId": release,
    }
    return service.persist_manifest(manifest, req, wire, session)


def inventory_content(bundle):
    """Keep source facts intact while excluding capture observation clocks."""
    value = copy.deepcopy(bundle)
    value.pop("capturedAt", None)
    value.pop("stockObservedAt", None)
    for name in ("inventory", "batches"):
        for row in value["resources"].get(name, {}).get("records", []):
            row.pop("asOf", None)
    return value


def guard_scoped(service, manifest, session, current=None):
    if manifest["sourceMode"] != service.settings.operations_source_mode:
        raise HubError("SOURCE_CHANGED", 409)
    scope = scope_from_wire(manifest["scope"])
    context = manifest["inventoryContext"]
    if current is None:
        values, refs = load_bundles(
            service, scope, [context["storeId"]], context["dateFrom"], context["dateTo"], session
        )
        bundle = values[0]
        enriched = completed_bundles(service, scope, values, refs, session)[0]
    else:
        bundle, refs, enriched = current
    if bundle["salesWindow"] != {"fromDate": context["dateFrom"], "toDate": context["dateTo"]}:
        raise HubError("SOURCE_CHANGED", 409)
    if bundle_version(bundle, refs) != context["sourceVersion"]:
        source = next((r for r in manifest["sourceFacts"] if r["storeId"] == context["storeId"]), None)
        if source is None:
            raise HubError("SOURCE_CHANGED", 409)
        frozen = service.read_fact(source, manifest["scope"], session)
        if canonical(inventory_content(frozen)) != canonical(inventory_content(bundle)):
            raise HubError("SOURCE_CHANGED", 409)
        # Observation dates affect arrivals, ordering dates, and batch consistency.
        # Recompute both rows so a timestamp-only refresh cannot hide those changes.
        previous = completed_bundles(service, scope, [frozen], manifest["sourceFacts"], session)[0]
        before = scoped_row(previous, context, manifest["request"]["skuIds"][0])
        after = scoped_row(enriched, context, manifest["request"]["skuIds"][0])
        before.pop("sourceDataAsOf", None)
        after.pop("sourceDataAsOf", None)
        if canonical(before) != canonical(after):
            raise HubError("SOURCE_CHANGED", 409)
    if (
        context_completion_hash(enriched, context, manifest["request"]["skuIds"][0])
        != manifest["completionHash"]
    ):
        raise HubError("SOURCE_CHANGED", 409)
    if enriched.get("attributionHash") != manifest.get("attributionHash"):
        raise HubError("SOURCE_CHANGED", 409)
    for ref in manifest.get("completionRefs", []) + manifest.get("attributionRefs", []):
        service.read_fact(ref, manifest["scope"], session)
    for ref in manifest["sourceFacts"]:
        service.read_fact(ref, manifest["scope"], session)
    if (
        manifest["sourceMode"] == "erp-readonly"
        and freshness(bundle["capturedAt"], service.settings.replenishment_max_age_minutes)["status"]
        != "FRESH"
    ):
        raise HubError("SOURCE_STALE", 409)
