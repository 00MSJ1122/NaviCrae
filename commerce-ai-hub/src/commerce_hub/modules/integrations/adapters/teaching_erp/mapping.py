import json
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError


def load_profile(settings):
    name = settings.erp_source_profile_id
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise HubError("ERP_MAPPING_NOT_CONFIGURED", 409)
    from commerce_hub.foundation.paths import ROOT

    try:
        p = json.loads((ROOT / "var/erp-profiles" / (name + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HubError("ERP_MAPPING_NOT_CONFIGURED", 409) from None
    if p.get("profileId") != name:
        raise HubError("ERP_MAPPING_DENIED", 403)
    return p


def check_mapping(p, scope, me):
    if (
        p.get("published") is not True
        or not p.get("mappingVersion")
        or p.get("localActorId") != scope["actorId"]
        or p.get("localTenantId") != scope["tenantId"]
        or p.get("environment") != scope["environment"]
        or p.get("localStoreId") not in scope["storeIds"]
        or p.get("erpActorId") != me.get("id")
        or any(type(p.get(k)) is not int or p[k] <= 0 for k in ("erpActorId", "erpTenantId", "erpStoreId"))
        or any(not isinstance(p.get(k), str) or not p[k] for k in ("platform", "store_name", "site"))
    ):
        raise HubError("ERP_MAPPING_DENIED", 403)
    if "scope" not in me:
        raise HubError("ERP_SCOPE_UNKNOWN", 403)
    upstream = me["scope"]
    if upstream is not None:
        if (
            not isinstance(upstream, dict)
            or not isinstance(upstream.get("shops"), list)
            or not isinstance(upstream.get("warehouses"), list)
        ):
            raise HubError("ERP_SCOPE_UNKNOWN", 403)
        if p["erpStoreId"] not in upstream["shops"]:
            raise HubError("ERP_SOURCE_DENIED", 403)
    return digest(p)


def check_shop(p, row):
    if (
        row.get("id") != p["erpStoreId"]
        or row.get("tenant_id") != p["erpTenantId"]
        or any(row.get(k) != p[k] for k in ("platform", "store_name", "site"))
    ):
        raise HubError("ERP_MAPPING_DENIED", 403)
