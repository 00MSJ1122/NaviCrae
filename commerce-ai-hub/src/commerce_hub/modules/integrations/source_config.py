from datetime import timedelta
from commerce_hub.foundation.clock import iso, parse_time, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.teaching_erp.mapping import load_profile


def describe_source(c, scope, facts, default_request):
    if c.settings.source_mode == "fixture":
        return {"sourceStatus": "SYNTHETIC", "captureTime": None, "missingFields": [], "captures": []}
    try:
        p = load_profile(c.settings)
    except HubError:
        return {"sourceStatus": "NOT_CONFIGURED", "captureTime": None, "missingFields": [], "captures": []}
    if (
        p.get("localActorId") != scope.actor_id
        or p.get("localTenantId") != scope.tenant_id
        or p.get("localStoreId") not in scope.store_ids
        or not p.get("published")
    ):
        return {"sourceStatus": "MAPPING_DENIED", "captureTime": None, "missingFields": [], "captures": []}
    captures = []
    for ref in sorted(facts, key=lambda f: f.observed_at, reverse=True):
        if ref.source_id in {x["sourceId"] for x in captures}:
            continue
        data = c.snapshots.read_fact(
            {
                "id": ref.id,
                "contentHash": ref.content_hash,
                "payloadRef": ref.payload_ref,
                "sourceVersion": ref.source_version,
                "sourceSystem": ref.source_system,
                "sourceId": ref.source_id,
            },
            scope.to_wire(),
        )
        if data["erpProfile"]["profileHash"] != digest(p):
            continue
        captures.append(
            {
                "sourceId": ref.source_id,
                "orderNumber": data["order"].get("order_sn"),
                "captureCompletedAt": data["captureCompletedAt"],
                "sourceVersion": ref.source_version,
                "missingFields": data["requiredFieldsMissing"],
                "marketplace": data["order"].get("platform"),
                "country": data["order"].get("country"),
                "productCategory": (data["products"][0].get("category") if data["products"] else None),
            }
        )
    if captures:
        first = captures[0]
        when = parse_time(first["captureCompletedAt"])
        default_request["asOf"] = first["captureCompletedAt"]
        default_request["window"] = {
            "from": iso(when - timedelta(days=30)),
            "to": first["captureCompletedAt"],
        }
        default_request["parameters"].update(
            intent="RETURN_GUIDANCE",
            purpose="ORDER_ASSESSMENT",
            subjectOrderId=first["sourceId"],
            marketplace=first["marketplace"],
            jurisdictionCountry=first["country"],
            productCategory=first["productCategory"] or "UNKNOWN",
        )
    return {
        "sourceStatus": "CAPTURED_READONLY" if captures else "NO_CAPTURE",
        "captureTime": captures[0]["captureCompletedAt"] if captures else None,
        "missingFields": captures[0]["missingFields"] if captures else [],
        "captures": captures,
    }
