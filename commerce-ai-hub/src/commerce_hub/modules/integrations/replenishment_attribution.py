"""Human confirmation of unresolved source rows, with one destination per source line."""

import copy
import json
from sqlalchemy import select
from commerce_hub.foundation.clock import canonical, digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import Actor, FactRecord, AuditEvent
from .data_completion import fact_ref

SYSTEM = "RP_SOURCE_ATTRIBUTION"


def apply_attributions(c, scope, bundle, session=None):
    if session is None:
        with c.db.uow() as s:
            return apply_attributions(c, scope, bundle, s)
    value = copy.deepcopy(bundle)
    rows = session.scalars(
        select(FactRecord)
        .where(
            FactRecord.tenant_id == scope.tenant_id,
            FactRecord.environment == scope.environment,
            FactRecord.store_id.in_(scope.store_ids),
            FactRecord.source_system == SYSTEM,
        )
        .order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())
    )
    latest, refs = {}, []
    for row in rows:
        if row.source_id in latest:
            continue
        latest[row.source_id] = None
        if not row.revoked:
            latest[row.source_id] = (
                json.loads(c.store.read(ArtifactRef(row.payload_ref, row.content_hash))),
                row,
            )
    pending = []
    for issue in value.get("attributionIssues", []):
        entry = latest.get(issue["id"])
        if not entry or entry[0]["sourceHash"] != issue.get("sourceHash"):
            pending.append(issue)
            continue
        body, row = entry
        refs.append(fact_ref(row))
        if body["storeId"] not in value["storeIds"]:
            continue
        name = "inventory" if issue["sourceType"] == "inventory" else "arrivals"
        group = value["resources"][name]
        group["status"] = "AVAILABLE"
        # Resolving one row cannot prove overall source completeness.
        group["records"].append(body["record"])
    value["attributionIssues"] = pending
    value["attributionRefs"] = refs
    value["attributionHash"] = digest(refs)
    return value


def save_attribution(c, scope, bundle, version, body):
    from .inventory import load_bundles, bundle_version

    CurrentAccess(c.db).check(scope.to_wire())
    issue = next((r for r in bundle.get("attributionIssues", []) if r["id"] == body.issueId), None)
    if not issue or issue.get("sourceHash") != body.sourceHash:
        raise HubError("SOURCE_CHANGED", 409)
    if body.storeId not in scope.store_ids or (
        issue["storeId"] != "TENANT_SHARED" and issue["storeId"] != body.storeId
    ):
        raise HubError("INVENTORY_STORE_DENIED", 403)
    products = {r["sku"]: r for r in bundle["resources"]["products"]["records"]}
    warehouses = {r["id"]: r for r in bundle["resources"]["warehouses"]["records"]}
    if body.sku not in products or body.warehouseId not in warehouses:
        raise HubError("INVENTORY_ATTRIBUTION_REQUIRED", 409)
    if issue.get("sku") and issue["sku"] != body.sku:
        raise HubError("MANUAL_INPUT_OVERRIDE_DENIED", 409)
    record = {
        "id": "manual-attribution:" + issue["id"],
        "sku": body.sku,
        "storeId": body.storeId,
        "warehouseId": body.warehouseId,
    }
    if issue["sourceType"] == "inventory":
        if body.available is None or body.available > body.quantity:
            raise HubError("MANUAL_INPUT_INVALID", 400)
        record.update(
            stock=str(body.quantity),
            available=str(body.available),
            unit=products[body.sku].get("unit"),
            asOf=bundle["stockObservedAt"],
            manualConfirmed=True,
        )
    else:
        if not body.eta or body.eta.tzinfo is None:
            raise HubError("MANUAL_INPUT_INVALID", 400)
        record.update(
            quantity=str(body.quantity),
            eta=body.eta.isoformat(),
            status="CONFIRMED",
            sourceType=issue["sourceType"],
        )
    saved = {
        "issueId": issue["id"],
        "sourceHash": body.sourceHash,
        "sourceVersion": version,
        "sku": body.sku,
        "storeId": body.storeId,
        "warehouseId": body.warehouseId,
        "record": record,
        "actorId": scope.actor_id,
        "filledAt": iso(utcnow()),
        "reason": body.reason,
    }
    artifact = c.store.put_immutable(canonical(saved).encode())
    with c.db.uow() as s:
        CurrentAccess(c.db).check(scope.to_wire(), s)
        actor = s.get(Actor, scope.actor_id)
        if not has_role(actor, "ANALYST"):
            raise HubError("ACTION_ROLE_DENIED", 403)
        values, refs = load_bundles(c, scope, bundle["storeIds"], session=s)
        if bundle_version(values[0], refs) != version:
            raise HubError("SOURCE_CHANGED", 409)
        old = s.scalar(
            select(FactRecord)
            .where(
                FactRecord.tenant_id == scope.tenant_id,
                FactRecord.environment == scope.environment,
                FactRecord.source_system == SYSTEM,
                FactRecord.source_id == issue["id"],
            )
            .order_by(FactRecord.observed_at.desc())
            .with_for_update()
        )
        if old and not old.revoked:
            previous = json.loads(c.store.read(ArtifactRef(old.payload_ref, old.content_hash)))
            if previous["sourceHash"] == body.sourceHash:
                raise HubError("ATTRIBUTION_ALREADY_CONFIRMED", 409)
        s.add(
            FactRecord(
                id=new_id(),
                tenant_id=scope.tenant_id,
                environment=scope.environment,
                store_id=body.storeId,
                source_system=SYSTEM,
                source_id=issue["id"],
                source_version=artifact.content_hash,
                kind="RP_ATTRIBUTION",
                payload_ref=artifact.path,
                content_hash=artifact.content_hash,
                observed_at=utcnow(),
            )
        )
        s.add(
            AuditEvent(
                id=new_id(),
                actor_id=scope.actor_id,
                event_type="ATTRIBUTION_CONFIRMED",
                reason_code="HUMAN_CONFIRMED_SOURCE_LINE",
                details_json={
                    k: saved[k]
                    for k in ("issueId", "sourceHash", "sourceVersion", "sku", "storeId", "warehouseId")
                },
            )
        )
    return saved
