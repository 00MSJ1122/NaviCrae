"""Sole aggregation owner for advertising spend and attribution efficiency."""
from decimal import Decimal
from commerce_hub.contracts.marketing import AdvertisingBundle
from commerce_hub.contracts.performance import aware
from commerce_hub.foundation.errors import HubError
from .performance import effective_rows, gap

RULE_VERSION = "ad-attribution/1"
FIELDS = {"impressions": "impressions", "clicks": "clicks", "attributed_orders": "attributedOrders",
          "spend": "spendCents", "attributed_sales": "attributedSalesCents"}
RATIOS = {"ctr": ("clicks", "impressions", "ratio"),
          "attributed_order_click_ratio": ("attributed_orders", "clicks", "ratio"),
          "cpc": ("spend", "clicks", "money"), "cpa": ("spend", "attributed_orders", "money"),
          "acos": ("spend", "attributed_sales", "ratio"),
          "roas": ("attributed_sales", "spend", "multiple")}


def aggregate_period(period, query, window, *, enforce_window=True):
    d = period.definition
    if enforce_window and d.attributionWindowDays != query.attributionWindowDays:
        raise HubError("ATTRIBUTION_WINDOW_MISMATCH", 400)
    rows = effective_rows(period.rows, query.asOf)
    gaps, values = [], {}
    from zoneinfo import ZoneInfo
    start = aware(window.from_).astimezone(ZoneInfo(query.businessTimezone)).date()
    end = aware(window.to).astimezone(ZoneInfo(query.businessTimezone)).date()
    from datetime import date
    for row in rows:
        if (row["storeId"] != query.storeId or row["currency"] != query.currency
                or query.campaignId is not None and row["campaignId"] != query.campaignId
                or not start <= date.fromisoformat(row["businessDate"]) < end):
            raise HubError("AD_ROW_SCOPE_MISMATCH", 400)
        if row["projectionLevel"] != d.projectionLevel:
            raise HubError("AD_MIXED_PROJECTION_LEVEL", 400)
        if d.countsAreSubsets is True and row["clicks"] is not None and row["impressions"] is not None:
            if row["clicks"] > row["impressions"]:
                raise HubError("AD_COUNT_DEFINITION_VIOLATION", 400)
    atomic = bool(d.atomicityProof)
    complete = period.coverage == "COMPLETE" and atomic
    if not complete:
        gaps.append(gap("ads.coverage", "广告范围或互斥粒度缺少完整证明；已采集量不代表全店。"))
    if not period.mature:
        gaps.append(gap("ads.maturity", "归因仍在回补；本期数值不能与成熟期直接比较。", False))
    for code, field in FIELDS.items():
        valid = atomic and all(r[field] is not None for r in rows)
        if code == "spend":
            valid = valid and bool(d.spendDeduplicationProof)
        value = sum((Decimal(r[field]) for r in rows), Decimal(0)) if valid else None
        if value is not None and code in {"spend", "attributed_sales"}:
            value /= Decimal(100)
        values[code] = value if complete else None
        if valid and not complete and rows:
            values["observed_" + code] = value
        if not valid:
            gaps.append(gap("ads." + code, "缺少可计算的 " + field + " 或消耗去重定义。"))
    for code, (num, den, _) in RATIOS.items():
        compatible = bool(d.attributionModel) and (code != "ctr" or d.countsAreSubsets is not None)
        n, denominator = values[num], values[den]
        values[code] = n / denominator if compatible and n is not None and denominator else None
    if not d.attributionModel or d.countsAreSubsets is None:
        gaps.append(gap("ads.definition", "归因模型或点击定义未确认；相关效率受限。"))
    available = any(v is not None for v in values.values())
    return {"values": values, "gaps": gaps, "quality": "UNAVAILABLE" if not available else
            "COMPLETE" if complete and not gaps else "PARTIAL", "confirmation": "NOT_APPLICABLE",
            "definition": d.model_dump(), "mature": period.mature}


def aggregate_advertising(bundle):
    b = AdvertisingBundle.model_validate(bundle)
    current = aggregate_period(b.current, b.query, b.query.window)
    baseline = aggregate_period(b.baseline, b.query, b.query.comparisonWindow, enforce_window=False) if b.baseline and b.query.comparisonWindow else None
    delta = {}
    comparison_gaps = []
    if baseline:
        comparable = (current["definition"] == baseline["definition"] and current["mature"]
                      and baseline["mature"] and current["quality"] == baseline["quality"] == "COMPLETE")
        if comparable:
            delta = {k: v - baseline["values"][k] if v is not None and baseline["values"].get(k) is not None
                     else None for k, v in current["values"].items()}
        else:
            comparison_gaps.append(gap("ads.comparison", "两期归因定义、成熟度或覆盖不同，不能给完整变化结论。", False))
    return {"current": current, "baseline": baseline, "delta": delta, "impacts": {},
            "comparisonGaps": comparison_gaps, "ruleVersion": RULE_VERSION}


def aggregate_store_spend(bundle, *, baseline=False):
    """Finance consumes this pure function, never runs the advertising Agent."""
    parsed = AdvertisingBundle.model_validate(bundle)
    if parsed.query.campaignId is not None:
        raise HubError("FULL_STORE_AD_SPEND_REQUIRED", 400)
    work = aggregate_advertising(bundle)
    period = work["baseline" if baseline else "current"]
    return period["values"]["spend"] if period is not None else None
