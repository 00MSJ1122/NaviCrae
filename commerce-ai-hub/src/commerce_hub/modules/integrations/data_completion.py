"""Version-bound manual facts. Original ERP data is never overwritten."""

import copy
import json
from decimal import Decimal
from sqlalchemy import select
from commerce_hub.foundation.clock import canonical, digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import has_role
from commerce_hub.infrastructure.mysql import FactRecord, Actor, AuditEvent
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.modules.domain.data_quality import scope_key
from commerce_hub.modules.domain.replenishment_inputs import input_fields, input_state
from commerce_hub.contracts.replenishment_inputs import ManualInputs

SYSTEM = "RP_DATA_COMPLETION"


def fact_ref(row):
    return {
        "id": row.id,
        "sourceId": row.source_id,
        "sourceSystem": row.source_system,
        "sourceVersion": row.source_version,
        "storeId": row.store_id,
        "contentHash": row.content_hash,
        "payloadRef": row.payload_ref,
        "observedAt": iso(row.observed_at),
    }


def load_completions(c, scope, bundle, version, session=None):
    if session is None:
        with c.db.uow() as s:
            return load_completions(c, scope, bundle, version, s)
    rows = session.scalars(
        select(FactRecord)
        .where(
            FactRecord.tenant_id == scope.tenant_id,
            FactRecord.environment == scope.environment,
            FactRecord.store_id.in_(bundle["storeIds"]),
            FactRecord.source_system == SYSTEM,
        )
        .order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())
    )
    result, refs, seen = {}, [], set()
    for row in rows:
        if row.source_id in seen:
            continue
        seen.add(row.source_id)
        if row.revoked:
            continue
        body = json.loads(c.store.read(ArtifactRef(row.payload_ref, row.content_hash)))
        if body["sourceVersion"] == version and (body.get("attributionHash") or digest([])) == (
            bundle.get("attributionHash") or digest([])
        ):
            result[body["scopeKey"]] = body
            refs.append(fact_ref(row))
    return result, refs


def with_completions(c, scope, bundle, version, session=None):
    value = copy.deepcopy(bundle)
    completions, refs = load_completions(c, scope, bundle, version, session)
    value["manualCompletions"] = completions
    value["completionRefs"] = refs
    return value


def save_completion(c, scope, bundle, version, row, values, reason):
    from commerce_hub.foundation.identity import CurrentAccess
    from commerce_hub.modules.domain.data_quality import row_fact

    CurrentAccess(c.db).check(scope.to_wire())
    values = ManualInputs.model_validate(values).model_dump(mode="json", exclude_none=True)
    base = row_fact(row)
    pending = {f["key"] for f in input_fields(base) if f["status"] != "READY"}
    if not values or set(values) - pending:
        raise HubError("MANUAL_INPUT_OVERRIDE_DENIED", 409)
    if any(input_state(k, v) != "READY" for k, v in values.items()):
        raise HubError("MANUAL_INPUT_INVALID", 400)
    merged = {**base, **values}
    for small, large in (("available", "stock"), ("defective", "inspected")):
        if (
            merged.get(small) is not None
            and merged.get(large) is not None
            and Decimal(str(merged[small])) > Decimal(str(merged[large]))
        ):
            raise HubError("MANUAL_INPUT_INVALID", 400)
    if not reason.strip():
        raise HubError("MANUAL_INPUT_REASON_REQUIRED", 400)
    sid = row["storeId"]
    key = scope_key(row["sku"], sid, row["warehouseId"])
    old = bundle.get("manualCompletions", {}).get(key, {})
    body = {
        "scopeKey": key,
        "sku": row["sku"],
        "storeId": sid,
        "warehouseId": row["warehouseId"],
        "sourceVersion": version,
        "values": {**old.get("values", {}), **values},
        "attributionHash": bundle.get("attributionHash") or digest([]),
        "actorId": scope.actor_id,
        "filledAt": iso(utcnow()),
        "reason": reason.strip(),
        "history": [
            *old.get("history", []),
            {
                "actorId": scope.actor_id,
                "values": values,
                "reason": reason.strip(),
                "filledAt": iso(utcnow()),
            },
        ][-100:],
    }
    artifact = c.store.put_immutable(canonical(body).encode())
    with c.db.uow() as s:
        CurrentAccess(c.db).check(scope.to_wire(), s)
        if not has_role(s.get(Actor, scope.actor_id), "ANALYST"):
            raise HubError("ACTION_ROLE_DENIED", 403)
        from commerce_hub.modules.integrations.inventory import load_bundles

        latest_bundles, current = load_bundles(c, scope, [sid], session=s)
        from .inventory import bundle_version

        if bundle_version(latest_bundles[0], current) != version:
            raise HubError("SOURCE_CHANGED", 409)
        actor = s.scalar(select(Actor).where(Actor.id == scope.actor_id).with_for_update())
        if not has_role(actor, "ANALYST"):
            raise HubError("ACTION_ROLE_DENIED", 403)
        from .replenishment_attribution import apply_attributions

        current_bundle = apply_attributions(c, scope, latest_bundles[0], s)
        current_values, _ = load_completions(c, scope, current_bundle, version, s)
        if canonical(current_values.get(key, {})) != canonical(old):
            raise HubError("SOURCE_CHANGED", 409)
        s.add(
            FactRecord(
                id=new_id(),
                tenant_id=scope.tenant_id,
                environment=scope.environment,
                store_id=sid,
                source_system=SYSTEM,
                source_id=key,
                source_version=artifact.content_hash,
                kind="RP_COMPLETION",
                payload_ref=artifact.path,
                content_hash=artifact.content_hash,
                observed_at=utcnow(),
            )
        )
        s.add(
            AuditEvent(
                id=new_id(),
                actor_id=scope.actor_id,
                event_type="DATA_COMPLETED",
                reason_code="MANUAL_CONFIRMATION",
                details_json={
                    "sku": row["sku"],
                    "storeId": sid,
                    "warehouseId": row["warehouseId"],
                    "fields": list(values),
                    "sourceVersion": version,
                },
            )
        )
    return body
