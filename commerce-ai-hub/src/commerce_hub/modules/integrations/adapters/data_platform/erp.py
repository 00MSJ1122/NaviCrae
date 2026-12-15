"""Read existing ERP resources; absence of normalized financial proof remains explicit."""
from datetime import date
from zoneinfo import ZoneInfo
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.contracts.performance import aware
from .client import PerformanceClient
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile, authorize_profile
from commerce_hub.modules.integrations.erp_connection import connection_id


def unavailable_bundle(scenario, query):
    if scenario == "CONTRIBUTION":
        period = {"coverage": "UNAVAILABLE", "cohortDefinition": "CONFIRMED_PAID_AT",
                  "feePolicyRef": "UNVERIFIED_NO_FINANCE_DEFINITION", "orders": []}
        return {"query": query, "current": period,
                "baseline": dict(period) if query["comparisonWindow"] else None, "advertising": None}
    definition = {"version": "UNVERIFIED_ERP_AD_DEFINITION", "attributionWindowDays": query["attributionWindowDays"],
                  "attributionModel": None, "projectionLevel": "UNVERIFIED", "atomicityProof": None,
                  "spendDeduplicationProof": None, "countsAreSubsets": None, "minorUnitsPerMajor": 100}
    period = {"coverage": "UNAVAILABLE", "mature": False, "definition": definition, "rows": []}
    return {"query": query, "current": period, "baseline": dict(period) if query["comparisonWindow"] else None}


def map_existing_ads(rows, query, connection, tenant):
    """Only trustworthy typed fields survive; no created_at-as-business-date/revision."""
    bundle = unavailable_bundle("ADS_OPERATIONS", query)
    for target, window in [("current", query["window"]), ("baseline", query["comparisonWindow"])]:
        if window is None:
            continue
        zone = ZoneInfo(query["businessTimezone"])
        start, end = (aware(window[k]).astimezone(zone).date() for k in ("from", "to"))
        projected = []
        for row in rows:
            try:
                day = date.fromisoformat(row.get("business_date", ""))
            except (TypeError, ValueError):
                continue
            if not start <= day < end or row.get("currency") != query["currency"]:
                continue
            if query["campaignId"] is not None and str(row.get("campaign_id")) != query["campaignId"]:
                continue
            # No source revision/effective timestamp means no reproducible asOf selection.
            if (not row.get("source_record_key") or not isinstance(row.get("_version"), int)
                    or not row.get("effective_at") or not row.get("projection_level")):
                continue
            projected.append({"storeId": query["storeId"], "campaignId": str(row["campaign_id"]),
                "businessDate": day.isoformat(), "currency": query["currency"],
                "sourceRecordKey": connection + ":" + str(tenant) + ":" + str(row["source_record_key"]),
                "sourceVersion": str(row["_version"]), "revision": row["_version"], "effectiveAt": row["effective_at"],
                "projectionLevel": row["projection_level"], "impressions": row.get("impressions"),
                "clicks": row.get("clicks"), "attributedOrders": row.get("attributed_orders"),
                "spendCents": row.get("spend_cents"), "attributedSalesCents": row.get("attributed_sales_cents"),
                "rowEvidenceRef": "ad-traffic-facts:" + str(row.get("id")) + ":" + digest(row)})
        bundle[target]["rows"] = projected
        # Existing ERP table provides no atomicity/coverage/attribution declaration.
        # Therefore this adapter never labels the entire business dataset complete.
    return bundle


async def capture(c, scope, scenario, query, client=None):
    from commerce_hub.modules.integrations.performance_sources import publish_capture
    if c.settings.performance_source_mode != "erp-readonly":
        raise HubError("SOURCE_NOT_CONFIGURED", 409)
    profile = load_operations_profile()
    async def collect(client):
        me, shops = await client.me(), await client.page("store-authorizations")
        shop = authorize_profile(profile, scope.to_wire(), me, shops, query["storeId"])
        if profile.get("businessTimezone") != query["businessTimezone"]:
            raise HubError("SOURCE_BUSINESS_TIMEZONE_MISMATCH", 409)
        resource = "sales-orders" if scenario == "CONTRIBUTION" else "ad-traffic-facts"
        rows = await client.rows(resource, shop["erpStoreId"], 5000 if scenario == "CONTRIBUTION" else 20000)
        if any(r.get("store_id") != shop["erpStoreId"] or r.get("tenant_id") != profile["sourceTenantId"] for r in rows):
            raise HubError("ERP_ROW_SCOPE_DENIED", 403)
        bundle = unavailable_bundle(scenario, query) if scenario == "CONTRIBUTION" else map_existing_ads(
            rows, query, connection_id(c.settings), profile["sourceTenantId"])
        issues = (["ERP缺少已确认paidAt、实收不含税、历史成本及互斥费用政策；订单amount没有代填。"]
                  if scenario == "CONTRIBUTION" else
                  ["ERP缺少原子粒度、归因模型、覆盖及可复现生效版本证明；不声称全店效率已完成。"])
        # Recheck the same source identity/mapping after bounded reads.
        authorize_profile(profile, scope.to_wire(), await client.me(), await client.page("store-authorizations"), query["storeId"])
        return publish_capture(c, scope, scenario, query, bundle, source_mode="erp-readonly",
            connection=connection_id(c.settings), mapping_hash=digest(profile),
            source_version="observed-" + digest({"rows": rows, "query": query})[:32], source_issues=issues)
    if client is not None:
        return await collect(client)
    async with PerformanceClient(c.settings) as erp:
        return await collect(erp)
