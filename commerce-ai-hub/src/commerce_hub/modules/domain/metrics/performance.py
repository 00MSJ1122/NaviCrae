"""Small pure utilities shared by financial and advertising rules."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from commerce_hub.contracts.performance import aware
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError


def money(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,8})?", value):
        raise HubError("INVALID_MONETARY_VALUE", 400)
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise HubError("INVALID_MONETARY_VALUE", 400) from None
    return amount


def display(value, ratio=False):
    if value is None:
        return None
    rounded = value.quantize(Decimal("0.000001") if ratio else Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(abs(rounded) if rounded == 0 else rounded, "f")


def effective_rows(rows, as_of):
    """Explicit revision ordering, never capture/arrival order. Conflicts fail closed."""
    cutoff = aware(as_of)
    selected, seen = {}, {}
    for row in rows:
        value = row.model_dump() if hasattr(row, "model_dump") else row
        key, version = value["sourceRecordKey"], value["sourceVersion"]
        revision, effective = value["revision"], aware(value["effectiveAt"])
        if effective > cutoff:
            continue
        body_hash = digest(value)
        conflict_key = (key, version)
        if conflict_key in seen and seen[conflict_key] != body_hash:
            raise HubError("SOURCE_VERSION_CONFLICT", 409)
        seen[conflict_key] = body_hash
        old = selected.get(key)
        if old:
            if old["revision"] == revision and digest(old) != body_hash:
                raise HubError("SOURCE_REVISION_CONFLICT", 409)
            if (revision > old["revision"] and effective < aware(old["effectiveAt"])) or (
                revision < old["revision"] and effective > aware(old["effectiveAt"])):
                raise HubError("SOURCE_REVISION_ORDER_INVALID", 409)
        if old is None or revision > old["revision"]:
            selected[key] = value
    return [selected[k] for k in sorted(selected)]


def gap(code, description, required=True):
    return {"requirementId": code, "kind": "FACT_DETAIL", "description": description,
            "required": required, "recoverableInSnapshot": False}
