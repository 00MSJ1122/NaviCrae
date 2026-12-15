from commerce_hub.foundation.clock import parse_time
from commerce_hub.foundation.errors import HubError


def select_applicable_policy(metadata, facts, request, release):
    if len(metadata) > release["metadataLimit"]:
        raise HubError("METADATA_LIMIT", 409)
    p = request["parameters"]
    required = release["requiredFamilies"][p["intent"]]
    eligible = []
    for ref in metadata:
        d = ref["metadata"]
        if (
            d["policyFamily"] not in required
            or d.get("marketplace") != p["marketplace"]
            or d.get("jurisdictionCountry") != p["jurisdictionCountry"]
            or p["productCategory"] not in d.get("productCategories", [])
        ):
            continue
        basis = d.get("dateBasis")
        if basis == "AS_OF":
            date = request["asOf"]
        elif basis == "ORDER_DELIVERED_AT":
            date = facts.get("deliveredAt")
        else:
            date = None
        if not date:
            raise HubError("POLICY_DATE_BASIS_UNKNOWN", 409)
        if not d.get("approvedBy") or not d.get("verificationDueAt") or not d.get("verifiedAt"):
            continue
        when = parse_time(date)
        asof = parse_time(request["asOf"])
        if parse_time(d["verifiedAt"]) > asof or asof >= parse_time(d["verificationDueAt"]):
            continue
        if when < parse_time(d["businessValidFrom"]) or (
            d.get("businessValidTo") and when >= parse_time(d["businessValidTo"])
        ):
            continue
        eligible.append(ref)
    result = []
    for family in required:
        matches = [r for r in eligible if r["metadata"]["policyFamily"] == family]
        replaced = set()
        for ref in matches:
            for old in ref["metadata"].get("supersedes", []):
                if not isinstance(old, dict) or not old.get("documentId") or not old.get("version"):
                    raise HubError("POLICY_SUPERSESSION_INVALID", 409)
                replaced.add((old["documentId"], old["version"]))
        selected = [r for r in matches if (r["documentId"], r["version"]) not in replaced]
        if not selected:
            raise HubError("APPLICABLE_POLICY_MISSING", 409)
        if len(selected) != 1:
            raise HubError("POLICY_CONFLICT", 409)
        result.extend(selected)
    return sorted(result, key=lambda r: (r["documentId"], r["version"]))
