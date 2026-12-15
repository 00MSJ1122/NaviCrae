from copy import deepcopy
from commerce_hub.contracts.contribution import COMPONENTS


def query(finance=True):
    q = {"storeId": "SA", "window": {"from": "2026-11-10T00:00:00Z", "to": "2026-11-11T00:00:00Z"},
         "comparisonWindow": None, "asOf": "2026-11-20T00:00:00Z", "currency": "USD", "businessTimezone": "UTC"}
    q.update({"includeAdvertising": False} if finance else {"campaignId": None, "attributionWindowDays": 7})
    return q


def finance():
    row = {"storeId": "SA", "orderId": "TEST:1", "paidAt": "2026-11-10T01:00:00Z", "currency": "USD",
           "sourceRecordKey": "TEST:1", "sourceVersion": "v1", "revision": 1,
           "effectiveAt": "2026-11-11T00:00:00Z", "paidExTax": "100.00", "refundTotal": "10.00",
           "platformFee": "5.00", "fulfillmentCost": "5.00", "cogs": "30.00", "cogsReversal": "0.00",
           "componentState": {k: {"coverage": "COMPLETE", "confirmation": "CONFIRMED",
               "applicability": "APPLICABLE", "evidenceRef": "test:ledger:" + k, "reasonCode": None} for k in COMPONENTS},
           "feePolicyRef": "test-policy:separate-components-v1", "rowEvidenceRef": "test:1"}
    return {"query": query(), "current": {"coverage": "COMPLETE", "cohortDefinition": "CONFIRMED_PAID_AT",
             "feePolicyRef": row["feePolicyRef"], "orders": [row], "feeDefinition": {
                 "version": row["feePolicyRef"], "evidenceRef": "test:disjoint-policy", "paidExTaxBeforeRefund": True,
                 "mutuallyExclusiveFees": True, "cogsExcludesFulfillment": True, "financialReversalConfirmed": True}}, "baseline": None, "advertising": None}


def ads():
    definition = {"version": "test-ad/1", "attributionWindowDays": 7, "attributionModel": "LAST_CLICK",
                  "projectionLevel": "CAMPAIGN_DAY", "atomicityProof": "test:exclusive-campaign-day",
                  "spendDeduplicationProof": "test:single-spend-view", "countsAreSubsets": True, "minorUnitsPerMajor": 100}
    rows = []
    for key, impressions, clicks, orders, cents, sales in [(1, 1000, 10, 1, 1000, 5000), (2, 3000, 90, 9, 9000, 45000)]:
        rows.append({"storeId": "SA", "campaignId": str(key), "businessDate": "2026-11-10", "currency": "USD",
                     "sourceRecordKey": "TEST:ad:" + str(key), "sourceVersion": "v1", "revision": 1,
                     "effectiveAt": "2026-11-11T00:00:00Z", "projectionLevel": "CAMPAIGN_DAY",
                     "impressions": impressions, "clicks": clicks, "attributedOrders": orders,
                     "spendCents": cents, "attributedSalesCents": sales, "rowEvidenceRef": "test:ad:" + str(key)})
    return {"query": query(False), "current": {"coverage": "COMPLETE", "mature": True, "definition": definition, "rows": rows}, "baseline": None}


def comparison(b):
    b = deepcopy(b)
    b["query"]["comparisonWindow"] = {"from": "2026-11-09T00:00:00Z", "to": "2026-11-10T00:00:00Z"}
    b["baseline"] = deepcopy(b["current"])
    for row in b["baseline"].get("orders", b["baseline"].get("rows", [])):
        if "paidAt" in row:
            row["paidAt"] = "2026-11-09T01:00:00Z"
        else:
            row["businessDate"] = "2026-11-09"
    return b
