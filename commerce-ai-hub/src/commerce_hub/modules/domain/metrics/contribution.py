"""Exact, read-only contribution rules; not company net profit."""
from decimal import Decimal
from commerce_hub.contracts.contribution import FinanceBundle, COMPONENTS
from commerce_hub.contracts.performance import aware
from commerce_hub.foundation.errors import HubError
from .performance import effective_rows, money, gap
from .advertising import aggregate_store_spend

RULE_VERSION = "contribution/1"
SIGNS = {"paidExTax": 1, "refundTotal": -1, "platformFee": -1,
         "fulfillmentCost": -1, "cogs": -1, "cogsReversal": 1}
CODES = {"paidExTax": "paid_ex_tax", "refundTotal": "refund_total", "platformFee": "platform_fee",
         "fulfillmentCost": "fulfillment_cost", "cogs": "cogs", "cogsReversal": "cogs_reversal"}


def aggregate_period(period, query, window):
    rows = effective_rows(period.orders, query.asOf)
    gaps, totals, known, confirmed = [], {}, {}, True
    scope_complete = period.coverage == "COMPLETE"
    policy_confirmed = period.feeDefinition is not None and period.feeDefinition.version == period.feePolicyRef
    if not policy_confirmed:
        gaps.append(gap("fin.fee_definition", "费用互斥、收入退款及成本包含关系未确认，不计算完整贡献。"))
    seen_orders = set()
    for row in rows:
        if (row["storeId"] != query.storeId or row["currency"] != query.currency
                or not aware(window.from_) <= aware(row["paidAt"]) < aware(window.to)):
            raise HubError("FINANCE_ROW_SCOPE_MISMATCH", 400)
        if row["orderId"] in seen_orders:
            raise HubError("FINANCE_ORDER_KEY_AMBIGUOUS", 400)
        seen_orders.add(row["orderId"])
    if not scope_complete:
        gaps.append(gap("fin.cohort", "收款订单群组覆盖不完整，不能以子集冒充全店贡献。"))
    for field in COMPONENTS:
        amount, complete = Decimal(0), scope_complete and (policy_confirmed or field == "paidExTax")
        for row in rows:
            state = row["componentState"][field]
            value = money(row[field])
            usable = (value is not None and state["coverage"] == "COMPLETE"
                      and state["applicability"] != "UNKNOWN" and row["feePolicyRef"] == period.feePolicyRef
                      and (policy_confirmed or field == "paidExTax"))
            if state["applicability"] == "NOT_APPLICABLE" and value != Decimal(0):
                raise HubError("INVALID_NON_APPLICABLE_COMPONENT", 400)
            if usable:
                amount += value
                confirmed &= state["confirmation"] != "PROVISIONAL"
            else:
                complete = False
        totals[CODES[field]] = amount if complete else None
        known[field] = amount
        if not complete:
            gaps.append(gap("fin." + CODES[field], "缺少完整或适用口径的 " + field + "；未知金额没有补零。"))
    before = (sum((totals[CODES[k]] * sign for k, sign in SIGNS.items()), Decimal(0))
              if all(v is not None for v in totals.values()) else None)
    credible_income = scope_complete and totals["paid_ex_tax"] is not None
    known_part = (sum((known[k] * sign for k, sign in SIGNS.items()), Decimal(0))
                  if credible_income and before is None else None)
    income = totals["paid_ex_tax"]
    totals.update({"paid_orders": Decimal(len(rows)) if scope_complete else None,
                   "contribution_before_ads": before, "known_contribution_before_ads": known_part,
                   "contribution_rate": before / income if before is not None and income else None})
    quality = "COMPLETE" if before is not None else "PARTIAL" if known_part is not None else "UNAVAILABLE"
    return {"values": totals, "quality": quality, "gaps": gaps,
            "confirmation": "CONFIRMED" if confirmed and quality == "COMPLETE" else "PROVISIONAL",
            "basis": [period.feePolicyRef, period.cohortDefinition,
                      period.feeDefinition.model_dump() if period.feeDefinition else None]}


def calculate_contribution(bundle):
    b = FinanceBundle.model_validate(bundle)
    current = aggregate_period(b.current, b.query, b.query.window)
    baseline = aggregate_period(b.baseline, b.query, b.query.comparisonWindow) if b.baseline and b.query.comparisonWindow else None
    if b.query.includeAdvertising:
        if b.advertising is not None:
            aq = b.advertising["query"]
            expected = b.query.model_dump(by_alias=True)
            if any(aq[k] != expected[k] for k in ("storeId", "window", "comparisonWindow", "asOf", "currency", "businessTimezone")):
                raise HubError("AD_SPEND_SCOPE_MISMATCH", 400)
        for period, is_baseline in ((current, False), (baseline, True)):
            if period is None:
                continue
            spend = aggregate_store_spend(b.advertising, baseline=is_baseline) if b.advertising is not None else None
            before = period["values"]["contribution_before_ads"]
            period["values"].update({"ad_spend": spend,
                "contribution_after_ads": before - spend if before is not None and spend is not None else None})
            if spend is None:
                period["gaps"].append(gap("fin.ad_spend", "缺少同店同窗完整广告消耗；广告前贡献仍然有效。"))
                if period["quality"] == "COMPLETE":
                    period["quality"] = "PARTIAL"
    delta, impacts, comparison_gaps = {}, {}, []
    if baseline:
        comparable = current["basis"] == baseline["basis"] and current["confirmation"] == baseline["confirmation"]
        if comparable:
            for field, sign in SIGNS.items():
                code = CODES[field]
                c, old = current["values"][code], baseline["values"][code]
                delta[code] = c - old if c is not None and old is not None else None
                impacts[code] = delta[code] * sign if delta[code] is not None else None
            c, old = current["values"]["contribution_before_ads"], baseline["values"]["contribution_before_ads"]
            delta["contribution_before_ads"] = c - old if c is not None and old is not None else None
            if delta["contribution_before_ads"] is not None:
                assert sum(impacts.values()) == delta["contribution_before_ads"]
            if b.query.includeAdvertising:
                for code in ("ad_spend", "contribution_after_ads"):
                    c, old = current["values"][code], baseline["values"][code]
                    delta[code] = c - old if c is not None and old is not None else None
                impacts["ad_spend"] = -delta["ad_spend"] if delta["ad_spend"] is not None else None
                if delta["contribution_after_ads"] is not None:
                    assert all(v is not None for v in impacts.values())
                    assert sum(impacts.values()) == delta["contribution_after_ads"]
        else:
            comparison_gaps.append(gap("fin.comparison", "费用政策或确认状态不同；不提供完整贡献变化。", False))
    return {"current": current, "baseline": baseline, "delta": delta, "impacts": impacts,
            "comparisonGaps": comparison_gaps, "ruleVersion": RULE_VERSION}
