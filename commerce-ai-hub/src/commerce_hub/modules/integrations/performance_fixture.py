"""Explicit synthetic demo source; never imported as live-error fallback."""
from copy import deepcopy
from commerce_hub.contracts.contribution import COMPONENTS
from commerce_hub.modules.integrations.performance_sources import publish_capture


def fixture_bundle(scenario, query):
    def period(window):
        if scenario == "CONTRIBUTION":
            row = {"storeId": query["storeId"], "orderId": "SYNTHETIC:order:" + window["from"],
                "paidAt": window["from"], "currency": query["currency"], "sourceRecordKey": "SYNTHETIC:" + window["from"],
                "sourceVersion": "fixture/1", "revision": 1, "effectiveAt": window["to"],
                "paidExTax": "100.00", "refundTotal": "10.00", "platformFee": "5.00", "fulfillmentCost": "5.00",
                "cogs": "30.00", "cogsReversal": "0.00", "feePolicyRef": "SYNTHETIC:separate-fees/1",
                "rowEvidenceRef": "SYNTHETIC:ledger", "componentState": {k: {"coverage": "COMPLETE",
                    "confirmation": "CONFIRMED", "applicability": "APPLICABLE", "evidenceRef": "SYNTHETIC:" + k,
                    "reasonCode": None} for k in COMPONENTS}}
            return {"coverage": "COMPLETE", "cohortDefinition": "CONFIRMED_PAID_AT", "feePolicyRef": row["feePolicyRef"], "orders": [row], "feeDefinition": {
                "version": row["feePolicyRef"], "evidenceRef": "SYNTHETIC:disjoint-policy", "paidExTaxBeforeRefund": True,
                "mutuallyExclusiveFees": True, "cogsExcludesFulfillment": True, "financialReversalConfirmed": True}}
        rows = []
        for i, imp, clicks, orders, spend, sales in [(1,1000,10,1,1000,5000),(2,3000,90,9,9000,45000)]:
            if query["campaignId"] is not None and query["campaignId"] != str(i):
                continue
            rows.append({"storeId": query["storeId"], "campaignId": str(i), "businessDate": __import__("datetime").datetime.fromisoformat(window["from"].replace("Z", "+00:00")).astimezone(
                    __import__("zoneinfo").ZoneInfo(query["businessTimezone"])).date().isoformat(),
                "currency": query["currency"], "sourceRecordKey": "SYNTHETIC:" + window["from"] + ":" + str(i),
                "sourceVersion": "fixture/1", "revision": 1, "effectiveAt": window["to"],
                "projectionLevel": "CAMPAIGN_DAY", "impressions": imp, "clicks": clicks, "attributedOrders": orders,
                "spendCents": spend, "attributedSalesCents": sales, "rowEvidenceRef": "SYNTHETIC:ad:" + str(i)})
        return {"coverage": "COMPLETE", "mature": True, "definition": {"version": "SYNTHETIC:ads/1",
            "attributionWindowDays": query["attributionWindowDays"], "attributionModel": "LAST_CLICK",
            "projectionLevel": "CAMPAIGN_DAY", "atomicityProof": "SYNTHETIC:exclusive",
            "spendDeduplicationProof": "SYNTHETIC:single-window", "countsAreSubsets": True, "minorUnitsPerMajor": 100}, "rows": rows}
    bundle = {"query": query, "current": period(query["window"]),
              "baseline": period(query["comparisonWindow"]) if query["comparisonWindow"] else None}
    if scenario == "CONTRIBUTION":
        bundle["advertising"] = None
        if query["includeAdvertising"]:
            aq = {k: deepcopy(v) for k, v in query.items() if k != "includeAdvertising"}
            aq.update(campaignId=None, attributionWindowDays=7)
            bundle["advertising"] = fixture_bundle("ADS_OPERATIONS", aq)
    return bundle


def capture_fixture(c, scope, scenario, query):
    return publish_capture(c, scope, scenario, query, fixture_bundle(scenario, query), source_mode="fixture")
