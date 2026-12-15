"""Deterministic bounded dependency closure shared by main explanation and A08."""
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError


def fact_projection(request, assessment, metrics, evidence, gaps):
    # Keep required domain conclusions and gaps, never silently slice a required closure.
    keys = {"fin.contribution_before_ads", "fin.known_contribution_before_ads", "fin.paid_ex_tax",
            "fin.contribution_after_ads", "fin.ad_spend", "fin.refund_total", "fin.fulfillment_cost",
            "fin.platform_fee", "fin.cogs", "fin.cogs_reversal", "fin.contribution_rate",
            "ads.spend", "ads.ctr", "ads.cpc", "ads.cpa", "ads.acos", "ads.roas",
            "ads.impressions", "ads.clicks", "ads.attributed_orders", "ads.attributed_sales", "ads.attributed_order_click_ratio"}
    # Include baseline facts whenever explaining changes; finance uses signed impacts,
    # advertising selects the seven efficiency/spend changes rather than every count delta.
    delta_keys = {"fin.contribution_before_ads", "fin.contribution_after_ads",
                  "ads.spend", "ads.ctr", "ads.attributed_order_click_ratio", "ads.cpc", "ads.cpa", "ads.acos", "ads.roas"}
    selected = [m for m in metrics if m["metricCode"] in keys
                or m["metricCode"].removesuffix(".baseline") in keys and m["metricCode"].endswith(".baseline")
                or m["metricCode"].removesuffix(".delta") in delta_keys and m["metricCode"].endswith(".delta")
                or m["metricCode"].startswith("fin.") and m["metricCode"].endswith(".impact")]
    # The selection is the same for main and review, with no source refresh.
    refs = {m["metricRef"] for m in selected}
    if len(selected) > 32 or len(evidence) > 8:
        raise HubError("NECESSARY_CONTEXT_LIMIT", 409)
    projection_assessment = {**assessment, "metricRefs": [r for r in assessment["metricRefs"] if r in refs]}
    if "anomalyMetricRefs" in projection_assessment:
        projection_assessment["anomalyMetricRefs"] = [r for r in assessment["anomalyMetricRefs"] if r in refs]
    facts = {"objective": request["parameters"]["question"], "scenarioInput": request,
             "assessment": projection_assessment, "metrics": selected, "evidence": evidence,
             "gaps": sorted(gaps, key=lambda x: x["requirementId"])}
    return facts, digest(facts)


def prompt_set_hash():
    from commerce_hub.foundation.paths import ROOT
    names = ("base-policy.md", "finance-system.md", "finance-procedure.md",
             "marketing-system.md", "marketing-procedure.md", "review-system.md", "review-procedure.md")
    return digest({name: digest((ROOT / "assets/ai" / name).read_bytes()) for name in names})
