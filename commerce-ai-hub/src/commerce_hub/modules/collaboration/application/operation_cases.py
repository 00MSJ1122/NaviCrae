"""Source-bound issue handling, with immutable notes and real business entry points."""

import re
from urllib.parse import urlencode

from sqlalchemy import select

from commerce_hub.foundation.clock import digest, iso, new_id
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role
from commerce_hub.infrastructure.mysql import Actor, AuditEvent

EVENT = "OPERATIONS_RECORD_HANDLED"
STATES = {"OPEN": "待处理", "IN_PROGRESS": "处理中", "PENDING_RECHECK": "已核对，待复查"}


def events(session, aid):
    return list(session.scalars(select(AuditEvent).where(
        AuditEvent.analysis_id == aid, AuditEvent.event_type == EVENT,
    ).order_by(AuditEvent.created_at, AuditEvent.id)))


def processing(rows, record_key):
    history = [row for row in rows if row.details_json["recordKey"] == record_key]
    latest = history[-1] if history else None
    return {
        "state": latest.details_json["state"] if latest else "OPEN",
        "stateLabel": STATES[latest.details_json["state"]] if latest else STATES["OPEN"],
        "revision": len(history),
        "note": latest.details_json["note"] if latest else "",
        "updatedAt": iso(latest.created_at) if latest else None,
        "history": [{"stateLabel": STATES[row.details_json["state"]],
                     "note": row.details_json["note"], "actorId": row.actor_id,
                     "at": iso(row.created_at)} for row in reversed(history)],
    }


def entry_points(c, fact, item):
    resource, identity = item["resource"], item["recordId"]
    source = next((row for row in fact["resources"].get(resource, {}).get("records", [])
                   if str(row.get("id")) == identity), {})
    links = []
    if item.get("sku") and resource in {"inventory", "quality", "qualityInspections"}:
        links.append({"label": "补齐商品与店仓数据", "url": "/workbench/replenishment?" + urlencode({
            "view": "data", "sku": item["sku"],
        }), "external": False})
    pages = {
        "inventory": "inventory", "purchaseOrders": "purchase-orders", "receipts": "inbounds",
        "qualityInspections": "inbounds", "transfers": "outbounds", "outbounds": "outbounds",
        "shippingPlans": "fba-plans", "shipments": "fba-shipments", "fbaDeliveries": "fba-delivery-orders",
        "supplierDeliveries": "receiving", "orders": "sales-orders", "tickets": "tickets",
        "returns": "rma-management", "refunds": "refund-orders", "voices": "review-management",
    }
    page = pages.get(resource)
    if page and c.settings.operations_source_mode == "erp-readonly":
        # Only known numeric source identities can open a specific ERP original.
        pattern = r"^(?:inventory|receipt|order|ticket|return|refund|qc:receipt):(\d+)(?::|$)"
        match = re.match(pattern, identity)
        source_id = str(source.get("sourceId") or (match[1] if match else ""))
        # RMA/VOC have a workflow view rather than a generic record dialog.
        exact = source_id.isdecimal() and int(source_id) > 0 and resource not in {"returns", "refunds", "voices"}
        url = c.settings.erp_base_url.rstrip("/") + "/#" + page
        if exact:
            url += "?record=" + source_id
        links.append({"label": "核对并处理 ERP 原始记录" if exact else "进入 ERP 对应业务处理",
                      "url": url, "external": True})
    if resource in {"receipts", "qualityInspections", "supplierDeliveries", "transfers", "outbounds", "shipments", "inventory"}:
        links.append({"label": "创建仓储处理单", "url": "/workbench/business-forms?" + urlencode({
            "store": fact["storeId"], "sku": item.get("sku") or "",
            "issue": item["recordLabel"],
        }), "external": False})
    return links


def handling_view(c, scope, aid, item):
    with c.db.uow() as session:
        c.analyses.authorize(session, scope, aid)
        return processing(events(session, aid), item["recordKey"])


def save_handling(c, scope, aid, manifest, item, body, key):
    if not key or len(key) > 128:
        raise HubError("IDEMPOTENCY_KEY_REQUIRED", 400)
    note = body.note.strip()
    if len(note) < 2:
        raise HubError("OPERATIONS_NOTE_REQUIRED", 400)
    fingerprint = digest(body.model_dump())
    request_key = digest([scope.actor_id, key])
    with c.db.uow() as session:
        CurrentAccess(c.db).check(scope.to_wire(), session)
        # Actor locking also serializes simultaneous edits of the same issue.
        actor = session.get(Actor, scope.actor_id, with_for_update=True)
        if not has_role(actor, "ANALYST"):
            raise HubError("ACTION_ROLE_DENIED", 403)
        c.analyses.authorize(session, scope, aid)
        rows = events(session, aid)
        old = next((row for row in rows if row.details_json["requestKey"] == request_key), None)
        if old:
            if old.details_json["requestHash"] != fingerprint:
                raise HubError("IDEMPOTENCY_CONFLICT", 409)
            return processing(rows, item["recordKey"])
        if processing(rows, item["recordKey"])["revision"] != body.revision:
            raise HubError("OPERATIONS_HANDLING_CHANGED", 409)
        session.add(AuditEvent(
            id=new_id(), actor_id=scope.actor_id, analysis_id=aid, event_type=EVENT,
            reason_code="MANUAL_FOLLOWUP", details_json={
                "recordKey": item["recordKey"], "resource": item["resource"], "recordId": item["recordId"],
                "storeId": manifest["request"]["parameters"]["storeId"],
                "sourceHash": manifest["facts"][0]["contentHash"],
                "state": body.state, "note": note, "requestKey": request_key, "requestHash": fingerprint,
            },
        ))
        session.flush()
        return processing(events(session, aid), item["recordKey"])
