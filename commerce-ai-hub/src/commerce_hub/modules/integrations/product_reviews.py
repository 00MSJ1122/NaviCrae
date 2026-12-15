"""Cross-store acquisition from ERP 商品评论, joined by explicit SPU master data."""

import json
from contextlib import nullcontext
from datetime import date, timedelta

from commerce_hub.foundation.clock import canonical, digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.domain.product_reviews import rating_summary
from commerce_hub.modules.integrations.erp_connection import connection_id, dataset_kind, erp_system
from commerce_hub.modules.integrations.adapters.erp_normalization import integer, source_id, text, business_date
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import (
    OperationsClient, authorize_profile, load_operations_profile,
)
from commerce_hub.modules.integrations.adapters.teaching_erp.pagination import read_pages


class ReviewClient(OperationsClient):
    max_calls = 600
    max_seconds = 240
    detail_resources = OperationsClient.detail_resources


def validate_window(start, end):
    try:
        if bool(start) != bool(end):
            raise ValueError()
        if start and (date.fromisoformat(start) > date.fromisoformat(end)
                      or (date.fromisoformat(end) - date.fromisoformat(start)) > timedelta(days=3660)):
            raise ValueError()
    except (ValueError, TypeError):
        raise HubError("REVIEW_WINDOW_INVALID", 400) from None


def profile_for(c, scope):
    if c.settings.operations_source_mode != "erp-readonly":
        raise HubError("REVIEW_ERP_REQUIRED", 409)
    profile = load_operations_profile()
    if (profile.get("connectionId", "TEACHING_ERP") != connection_id(c.settings)
            or profile.get("actorId") != scope.actor_id
            or profile.get("tenantId") != scope.tenant_id
            or profile.get("environment") != scope.environment):
        raise HubError("REVIEW_MAPPING_REQUIRED", 403)
    return profile


def capture_stores(capture):
    return capture.get("storeIds") or [capture["storeId"]]


def selected_stores(profile, scope, requested=None):
    if isinstance(requested, str):
        requested = [requested]
    if requested is None:
        requested = [p["localStoreId"] for p in profile.get("stores", []) if p["localStoreId"] in scope.store_ids]
    if (not requested or len(set(requested)) != len(requested)
            or not set(requested) <= set(scope.store_ids)):
        raise HubError("REVIEW_STORE_DENIED", 403)
    for store in requested:
        if sum(p["localStoreId"] == store for p in profile.get("stores", [])) != 1:
            raise HubError("REVIEW_MAPPING_REQUIRED", 403)
    return sorted(requested)


def product_key(row):
    # SPU comes only from an explicit ERP master field. Never infer it from a SKU prefix/name.
    if row.get("spu"):
        return "spu:" + row["spu"]
    return "unmapped:" + row["id"]


def project_rows(rows, p, start=None, end=None):
    projected, seen, warnings = [], {}, []
    excluded = {"deleted": 0, "outsideWindow": 0, "unknownDate": 0, "duplicates": 0}
    store = p.get("localStoreId", str(p["erpStoreId"]))
    for row in rows:
        if source_id(row.get("store_id")) != p["erpStoreId"]:
            raise HubError("REVIEW_SOURCE_SCOPE_DENIED", 403)
        if row.get("platform") and row["platform"] != p["platform"]:
            raise HubError("REVIEW_SOURCE_SCOPE_DENIED", 403)
        if str(row.get("visibility") or "").lower() in {"deleted", "已删除"}:
            excluded["deleted"] += 1
            continue
        day = business_date(row.get("business_date")) or business_date(str(row.get("created_at") or "")[:10])
        if start and not day:
            excluded["unknownDate"] += 1
            continue
        if start and not start <= day <= end:
            excluded["outsideWindow"] += 1
            continue
        rid = str(row["id"])
        source_key = text(row.get("source_record_key")) or rid
        rating = integer(row.get("rating"))
        item = {
            "id": "r" + digest([store, source_key])[:24], "sourceReviewId": rid, "sourceKey": source_key,
            "storeId": store, "storeName": p.get("store_name", store), "platform": p["platform"],
            "sku": text(row.get("sku")), "listingId": str(row["listing_id"]) if row.get("listing_id") else None,
            "rating": rating if rating and 1 <= rating <= 5 else None,
            "title": str(row.get("title") or ""), "body": str(row.get("body") or ""),
            "businessDate": day, "createdAt": row.get("created_at"),
        }
        item["text"] = "\n".join(x for x in (item["title"], item["body"]) if x)
        item["productKey"] = product_key(item)
        meaning = {k: v for k, v in item.items() if k not in {"id", "sourceReviewId", "createdAt", "productKey"}}
        if source_key in seen:
            excluded["duplicates"] += 1
            if seen[source_key] != meaning:
                warnings.append("REVIEW_DUPLICATE_CONFLICT")
            continue
        seen[source_key] = meaning
        projected.append(item)
    return projected, excluded, sorted(set(warnings))


def product_metadata(product):
    explicit = [text(product.get(k)) for k in ("spu", "spu_code") if text(product.get(k))]
    if len(set(explicit)) > 1:
        return None
    # This ERP's style is its maintained 款式编码; colour and size are separate fields.
    spu = explicit[0] if explicit else text(product.get("style"))
    if not spu or len(spu) > 180:
        return None
    name = text(product.get("spu_name")) or text(product.get("name"))
    if not product.get("spu_name") and name:
        suffix = " ".join(str(product.get(k) or "").strip() for k in ("color", "size")).strip()
        if suffix and name.endswith(" " + suffix):
            name = name[:-len(suffix)].strip()
    return {
        "spu": spu, "spuSource": "products.spu" if explicit else "products.style",
        "productName": text(product.get("name")), "spuName": name or spu,
        "supplierName": text(product.get("supplier_name")),
        "color": text(product.get("color")), "size": text(product.get("size")),
    }


def catalog(capture):
    grouped = {}
    for row in capture["reviews"]:
        key = row["productKey"]
        if key not in grouped:
            grouped[key] = {
                "key": key, "spu": row.get("spu"),
                "name": row.get("spuName") or row.get("productName") or row.get("sku") or "SPU 待补充",
                "sku": row.get("sku"), "listingId": row.get("listingId"),
                "supplierName": row.get("supplierName"), "reviews": [],
            }
        grouped[key]["reviews"].append(row)
    result = []
    for product in grouped.values():
        reviews = product.pop("reviews")
        variants, stores = {}, {}
        for row in reviews:
            variant = variants.setdefault(row.get("sku"), {
                "sku": row.get("sku"), "color": row.get("color"), "size": row.get("size"),
                "reviewCount": 0, "storeIds": [],
            })
            variant["reviewCount"] += 1
            sid = row.get("storeId", capture["storeId"])
            if sid not in variant["storeIds"]:
                variant["storeIds"].append(sid)
            stores.setdefault(sid, {"id": sid, "name": row.get("storeName", capture["storeName"]), "reviewCount": 0})["reviewCount"] += 1
        suppliers = sorted({r["supplierName"] for r in reviews if r.get("supplierName")})
        result.append({**product, "variants": list(variants.values()), "skus": sorted(s for s in variants if s),
                       "stores": list(stores.values()), "storeCount": len(stores), "supplierNames": suppliers,
                       "supplierName": "、".join(suppliers) or None, **rating_summary(reviews)})
    return sorted(result, key=lambda p: (p["key"].startswith("unmapped:"), -p["reviewCount"], p["key"]))


def store_capture(c, scope, value, session=None):
    if not set(capture_stores(value)) <= set(scope.store_ids):
        raise HubError("REVIEW_STORE_DENIED", 403)
    artifact = c.store.put_immutable(canonical(value).encode())
    fid = new_id()
    with (nullcontext(session) if session is not None else c.db.uow()) as session:
        CurrentAccess(c.db).check(scope.to_wire(), session)
        session.add(FactRecord(
            id=fid, tenant_id=scope.tenant_id, environment=scope.environment,
            store_id=value["storeId"], source_system=erp_system(c.settings, "REVIEWS"),
            source_id="reviews:" + digest(capture_stores(value))[:24], source_version=artifact.content_hash,
            kind="PRODUCT_REVIEWS", payload_ref=artifact.path, content_hash=artifact.content_hash,
            observed_at=utcnow(),
        ))
    return {**value, "captureId": fid}


def load_capture(c, scope, capture_id, session=None):
    if session is None:
        with c.db.uow() as transaction:
            return load_capture(c, scope, capture_id, transaction)
    CurrentAccess(c.db).check(scope.to_wire(), session)
    profile = profile_for(c, scope)
    row = session.get(FactRecord, capture_id)
    if (not row or row.revoked or row.tenant_id != scope.tenant_id or row.environment != scope.environment
            or row.store_id not in scope.store_ids or row.kind != "PRODUCT_REVIEWS"
            or row.source_system != erp_system(c.settings, "REVIEWS")):
        raise HubError("REVIEW_CAPTURE_DENIED", 403)
    value = json.loads(c.store.read(ArtifactRef(row.payload_ref, row.content_hash)))
    if not set(capture_stores(value)) <= set(scope.store_ids):
        raise HubError("REVIEW_CAPTURE_DENIED", 403)
    if value.get("mappingHash") != digest(profile):
        raise HubError("REVIEW_MAPPING_CHANGED", 409)
    return {**value, "captureId": capture_id}

async def revalidate_source(c, scope, capture):
    profile = profile_for(c, scope)
    if capture["mappingHash"] != digest(profile):
        raise HubError("REVIEW_MAPPING_CHANGED", 409)
    async with ReviewClient(c.settings) as client:
        me, shops = await client.me(), await client.page("store-authorizations")
        for store in capture_stores(capture):
            authorize_profile(profile, scope.to_wire(), me, shops, store)
    CurrentAccess(c.db).check(scope.to_wire())


async def capture_reviews(c, scope, store_ids=None, start=None, end=None, client=None, *, publish=True):
    CurrentAccess(c.db).check(scope.to_wire())
    validate_window(start, end)
    profile = profile_for(c, scope)
    requested = selected_stores(profile, scope, store_ids)

    async def collect(client):
        me, shops = await client.me(), await client.page("store-authorizations")
        mappings = [authorize_profile(profile, scope.to_wire(), me, shops, sid) for sid in requested]
        reviews, warnings, stores = [], [], []
        excluded = {"deleted": 0, "outsideWindow": 0, "unknownDate": 0, "duplicates": 0}
        for p in mappings:
            raw, complete, reason = await read_pages(client, "customer-voice", {
                "store_id": p["erpStoreId"], "kind": "reviews",
            }, max_pages=120)
            if not complete and not raw:
                raise HubError(reason or "REVIEW_CAPTURE_FAILED", 409)
            projected, skipped, notices = project_rows(raw, p, start, end)
            reviews.extend(projected)
            warnings.extend(notices)
            if reason:
                warnings.append(reason)
            for key, count in skipped.items():
                excluded[key] += count
            stores.append({"id": p["localStoreId"], "name": p["store_name"], "platform": p["platform"],
                           "reviewCount": len(projected), "coverage": "COMPLETE" if complete else "PARTIAL",
                           "excluded": skipped})
        if excluded["unknownDate"]:
            warnings.append("REVIEW_DATE_UNKNOWN")
        metadata = {}
        for sku in sorted({r["sku"] for r in reviews if r["sku"]}):
            if getattr(client, "calls", 0) >= client.max_calls - 10:
                warnings.append("REVIEW_PRODUCT_METADATA_PARTIAL")
                break
            try:
                candidates = await client.page("products", {"field": "sku", "q": sku, "match": "exact"})
                matches = [r for r in candidates if r.get("sku") == sku
                           and (r.get("tenant_id") is None or r["tenant_id"] == profile["sourceTenantId"])]
                if len(matches) == 1:
                    value = product_metadata(matches[0])
                    if value:
                        metadata[sku] = value
            except HubError:
                warnings.append("REVIEW_PRODUCT_METADATA_PARTIAL")
                break
        for row in reviews:
            row.update(metadata.get(row["sku"], {}))
            row["productKey"] = product_key(row)
        unmapped = sum(not r.get("spu") for r in reviews)
        if unmapped:
            warnings.append("REVIEW_SPU_UNMAPPED")
        final_me, final_shops = await client.me(), await client.page("store-authorizations")
        for sid in requested:
            authorize_profile(profile, scope.to_wire(), final_me, final_shops, sid)
        value = {
            "schemaVersion": "product-reviews-spu-v2", "grouping": "SPU", "storeIds": requested, "stores": stores,
            "storeId": requested[0], "storeName": "、".join(s["name"] for s in stores),
            "connectionId": connection_id(c.settings), "mappingHash": digest(profile),
            "capturedAt": iso(utcnow()), "sourceLabel": "ERP · 客服 / 商品评论",
            "sourceEndpoint": "/api/v1/customer-voice?kind=reviews",
            "datasetKind": dataset_kind(c.settings), "dateFrom": start, "dateTo": end,
            "windowLabel": f"{start} 至 {end}" if start else "全部已采集评论",
            "coverage": "COMPLETE" if all(s["coverage"] == "COMPLETE" for s in stores)
                        and "REVIEW_DUPLICATE_CONFLICT" not in warnings else "PARTIAL",
            "warnings": sorted(set(warnings)), "excluded": excluded, "reviews": reviews,
            "unmappedReviewCount": unmapped,
        }
        return store_capture(c, scope, value) if publish else value

    if client is not None:
        return await collect(client)
    async with ReviewClient(c.settings) as actual:
        return await collect(actual)
