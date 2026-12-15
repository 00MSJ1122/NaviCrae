"""Freeze manual completion together with its original immutable ERP fact."""

from pydantic import ValidationError

from commerce_hub.contracts.replenishment_inputs import ManualInputs
from commerce_hub.foundation.clock import canonical, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import has_role
from commerce_hub.infrastructure.mysql import Actor, FactRecord
from commerce_hub.modules.domain.replenishment_inputs import missing_inputs


def freeze_manual_inputs(service, req, wire, payload, source_ref, s):
    params = req["parameters"]
    if not has_role(s.get(Actor, wire["actorId"]), "ANALYST"):
        raise HubError("ACTION_ROLE_DENIED", 403)
    if params.get("inputSourceVersion") != source_ref["sourceVersion"]:
        raise HubError("SOURCE_CHANGED", 409)
    reason = str(params.get("manualInputReason") or "").strip()
    if not reason or len(reason) > 500:
        raise HubError("MANUAL_INPUT_REASON_REQUIRED", 400)
    try:
        values = ManualInputs.model_validate(params["manualInputs"]).model_dump(mode="json", exclude_none=True)
    except ValidationError as exc:
        raise HubError("MANUAL_INPUT_INVALID", 400) from exc
    required = {field["key"] for field in missing_inputs(payload)}
    allowed = {field["key"] for field in missing_inputs(payload, required_only=False)}
    if set(values) - allowed:
        raise HubError("MANUAL_INPUT_OVERRIDE_DENIED", 409)
    if not values or required - set(values):
        raise HubError("MANUAL_INPUTS_REQUIRED", 409, fields=sorted(required - set(values)))
    merged = {**payload, **values}
    from decimal import Decimal

    for small, large in (("available", "stock"), ("defective", "inspected")):
        if merged.get(small) is not None and merged.get(large) is not None and Decimal(str(merged[small])) > Decimal(str(merged[large])):
            raise HubError("MANUAL_INPUT_INVALID", 400)
    if "inspected" in values or "defective" in values:
        merged["defect"] = {**payload.get("defect", {}),
                            **{k: merged.get(k) for k in ("inspected", "defective")}}
    audit = {
        "values": values,
        "actorId": wire["actorId"],
        "filledAt": iso(utcnow()),
        "reason": reason,
        "sourceVersion": source_ref["sourceVersion"],
    }
    artifact = service.store.put_immutable(canonical({**merged, "manualInputAudit": audit}).encode())
    row = FactRecord(
        id=new_id(), tenant_id=wire["tenantId"], environment=wire["environment"],
        store_id=source_ref["storeId"], source_system="MANUAL_RP_INPUT",
        source_id=payload["sku"], source_version=artifact.content_hash, kind="SKU",
        payload_ref=artifact.path, content_hash=artifact.content_hash, observed_at=utcnow(),
    )
    s.add(row)
    s.flush()
    return {
        "id": row.id, "sourceId": row.source_id, "sourceSystem": row.source_system,
        "sourceVersion": row.source_version, "storeId": row.store_id,
        "contentHash": row.content_hash, "payloadRef": row.payload_ref, "observedAt": iso(row.observed_at),
    }
