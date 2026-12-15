import copy
from sqlalchemy import select
from commerce_hub.foundation.clock import canonical, digest, iso, new_id, parse_time, utcnow
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.integrations.adapters.teaching_erp.mapping import check_mapping, check_shop
from commerce_hub.modules.integrations.adapters.teaching_erp.mapper import project_bundle, safe, ORDER, items
from commerce_hub.modules.integrations.adapters.erp_normalization import normalize_row


def anchor(order, tz):
    order = normalize_row("sales-orders", order)
    return {**safe(order, ORDER, tz), "item_list": items(order)}


async def collect(client, profile, scope, order_sn, source_timezone=""):
    if not isinstance(order_sn, str) or not order_sn.strip() or len(order_sn) > 128:
        raise HubError("ERP_ORDER_REFERENCE_REQUIRED")
    started = iso(utcnow())
    mapping_hash = check_mapping(profile, scope, await client.me())
    shops = await client.page("store-authorizations")
    matches = [x for x in shops if x.get("id") == profile["erpStoreId"]]
    if len(matches) != 1:
        raise HubError("ERP_MAPPING_DENIED", 403)
    check_shop(profile, matches[0])
    # One client enforces the 20-request/30-second TOTAL bound across both attempts.
    for _ in range(2):
        rows = await client.page("sales-orders", {"field": "order_sn", "q": order_sn, "match": "exact"})
        if len(rows) != 1 or rows[0].get("order_sn") != order_sn:
            raise HubError("ERP_EXACT_MATCH_FAILED", 409)
        order = await client.detail("sales-orders", rows[0]["id"])
        if order.get("id") != rows[0]["id"]:
            raise HubError("ERP_EXACT_MATCH_FAILED", 409)
        # Authorize exact tenant/store BEFORE reading associated resources.
        project_bundle(order, [], [], profile, order_sn, source_timezone)
        products = []
        for sku in sorted({x["sku"] for x in items(order)}):
            found = await client.page("products", {"field": "sku", "q": sku, "match": "exact"})
            if len(found) != 1 or found[0].get("sku") != sku:
                raise HubError("ERP_EXACT_MATCH_FAILED", 409)
            product = await client.detail("products", found[0]["id"])
            if product.get("id") != found[0]["id"] or product.get("sku") != sku:
                raise HubError("ERP_EXACT_MATCH_FAILED", 409)
            products.append(product)
        returned = await client.page("sales-returns", {"order_id": order["id"]})
        returns = []
        for header in returned:
            if header.get("order_id") != order["id"]:
                raise HubError("ERP_RETURN_ORDER_MISMATCH", 409)
            record = await client.detail("sales-returns", header["id"])
            if record.get("id") != header["id"]:
                raise HubError("ERP_EXACT_MATCH_FAILED", 409)
            returns.append(record)
        projection = project_bundle(order, products, returns, profile, order_sn, source_timezone)
        end = await client.detail("sales-orders", order["id"])
        if anchor(end, source_timezone) != anchor(order, source_timezone):
            continue
        if check_mapping(profile, scope, await client.me()) != mapping_hash:
            raise HubError("ERP_SOURCE_CHANGED", 409)
        return {
            **projection,
            "captureStartedAt": started,
            "captureCompletedAt": iso(utcnow()),
            "erpProjectionHash": digest(projection),
            "sourceUpdatedAt": projection["order"].get("updated_at"),
            "erpProfile": {
                "profileId": profile["profileId"],
                "mappingVersion": profile["mappingVersion"],
                "profileHash": mapping_hash,
            },
            "sourceSystem": "TEACHING_ERP",
            "sourceId": "TEACHING_ERP:sales-orders:" + str(order["id"]),
            "captureConsistency": "BOUNDED_OBSERVATION_NOT_UPSTREAM_ATOMIC",
        }
    raise HubError("ERP_SOURCE_CHANGED", 409)


def publish(db, store, scope, data):
    wire = scope.to_wire()
    if data.get("storeId") not in wire["storeIds"] or data.get("sourceSystem") != "TEACHING_ERP":
        raise HubError("ERP_MAPPING_DENIED", 403)
    frozen = copy.deepcopy(data)
    artifact = store.put_immutable(canonical(frozen).encode())
    version = "observed-sha256:" + artifact.content_hash
    with db.uow() as s:
        CurrentAccess(db).check(wire, s)
        old = s.scalar(
            select(FactRecord).where(
                FactRecord.tenant_id == wire["tenantId"],
                FactRecord.environment == wire["environment"],
                FactRecord.source_system == "TEACHING_ERP",
                FactRecord.source_id == data["sourceId"],
                FactRecord.source_version == version,
            )
        )
        if old:
            if old.revoked or old.store_id != data["storeId"]:
                raise HubError("ERP_MAPPING_DENIED", 403)
            return {
                "sourceId": old.source_id,
                "sourceVersion": old.source_version,
                "contentHash": old.content_hash,
            }
        s.add(
            FactRecord(
                id=new_id(),
                tenant_id=wire["tenantId"],
                environment=wire["environment"],
                store_id=data["storeId"],
                source_system="TEACHING_ERP",
                source_id=data["sourceId"],
                source_version=version,
                kind="ORDER",
                payload_ref=artifact.path,
                content_hash=artifact.content_hash,
                observed_at=parse_time(data["captureCompletedAt"]),
            )
        )
    return {
        "sourceId": data["sourceId"],
        "sourceVersion": version,
        "contentHash": artifact.content_hash,
        "captureCompletedAt": data["captureCompletedAt"],
        "missingFields": data["requiredFieldsMissing"],
    }
