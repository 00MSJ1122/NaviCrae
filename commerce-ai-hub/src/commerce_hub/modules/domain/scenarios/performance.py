"""Shared mechanical evidence/Metric packaging, with no business formulas."""
import json
from decimal import Decimal
from commerce_hub.contracts.analysis import TaskLease
from commerce_hub.contracts.scenarios import assessment_key
from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.modules.domain.metrics.performance import display
from commerce_hub.modules.domain.prepared import complete, initial, validate_stage


def packed(work):
    return json.loads(json.dumps(work, default=lambda x: str(x) if isinstance(x, Decimal) else x))


def raw_metrics(work, query, prefix):
    result = []
    for suffix, values, window in [("", work["current"]["values"], query["window"]),
            (".baseline", work["baseline"]["values"] if work["baseline"] else {}, query["comparisonWindow"]),
            (".delta", work["delta"], query["window"]), (".impact", work["impacts"], query["window"])]:
        for code, value in values.items():
            if code == "known_contribution_before_ads" and value is None:
                continue
            ratio = code in {"ctr", "attributed_order_click_ratio", "acos", "roas", "contribution_rate"}
            count = code in {"impressions", "clicks", "attributed_orders", "paid_orders"} or code.startswith("observed_") and code.removeprefix("observed_") in {"impressions", "clicks", "attributed_orders"}
            unit = "count" if count else "multiple" if code == "roas" else "ratio" if ratio else query["currency"]
            rendered = str(int(Decimal(value))) if count and value is not None else display(Decimal(value), ratio) if value is not None else None
            result.append({"metricCode": prefix + "." + code + suffix, "value": rendered,
                           "unit": unit, "window": window,
                           "status": "MISSING" if value is None else "PARTIAL" if code.startswith("observed_") or code.startswith("known_") else "COMPLETE"})
    return result


class PerformanceHandler:
    early_terminal_stages = frozenset()
    work_key = ""
    prefix = ""

    async def observe(self, ctx, request, services, previous, name):
        value = complete(previous, name)
        ref = ctx.manifest["facts"][0]
        # Validate original fact under current identity; rows stay outside Prepared.
        services.snapshot_reader.read_fact(ref, ctx.manifest["scope"])
        value["work"]["sourceRefs"] = [ref]
        return value

    async def calculate(self, ctx, request, services, previous, name, calculator):
        value = complete(previous, name)
        payload = services.snapshot_reader.read_fact(value["work"]["sourceRefs"][0], ctx.manifest["scope"])
        work = calculator(payload["bundle"])
        value["work"][self.work_key] = packed(work)
        gaps = work["current"]["gaps"] + work["comparisonGaps"]
        if work["baseline"]:
            for g in work["baseline"]["gaps"]:
                existing = next((x for x in gaps if x["requirementId"] == g["requirementId"]), None)
                if existing is not None:
                    existing["description"] = "当前期间和比较期间：" + existing["description"]
                else:
                    gaps.append({**g, "requirementId": g["requirementId"] + ".baseline",
                                 "description": "比较期间：" + g["description"]})
        value["work"]["requiredGaps"] = sorted({g["requirementId"]: g for g in gaps}.values(), key=lambda x: x["requirementId"])
        value["work"]["metrics"] = raw_metrics(work, payload["query"], self.prefix)
        return value

    async def prepare_evidence(self, ctx, request, services, previous):
        value = complete(previous, "prepare_evidence")
        ref = value["work"]["sourceRefs"][0]
        source = {"kind": "FACT", **{k: ref[k] for k in ("sourceSystem", "sourceId", "sourceVersion", "contentHash")}, "locator": "performance"}
        body = canonical(services.snapshot_reader.read_fact(ref, ctx.manifest["scope"])).encode()
        eid = services.evidence_sink.register(TaskLease(ctx.binding, ctx.binding["agentId"], "DOMAIN"), source, body)
        work = value["work"][self.work_key]
        metrics = [{**m, "metricRef": ctx.binding["analysisId"] + ":" + m["metricCode"],
                    "grouping": {"storeId": request["parameters"]["storeId"], "skuId": None, "warehouseId": None},
                    "ruleVersion": work["ruleVersion"], "evidenceIds": [eid]} for m in value["work"]["metrics"]]
        gaps = value["work"]["requiredGaps"]
        assessment = {"assessmentVersion": "finance/1" if self.prefix == "fin" else "marketing/1",
            "questionKind": request["parameters"]["questionKind"], "scopeRef": ctx.manifest["scope"]["scopeHash"],
            "windowRef": "request.window", "asOfRef": "request.asOf", "ruleVersion": work["ruleVersion"],
            "metricRefs": [m["metricRef"] for m in metrics], "quality": work["current"]["quality"],
            "confirmation": work["current"]["confirmation"], "applicability": "APPLICABLE",
            "reasonCodes": sorted({g["requirementId"] for g in gaps}), "evidenceIds": [eid],
            "requiredGapRefs": [g["requirementId"] for g in gaps]}
        if self.prefix == "fin":
            assessment.update(reconciliation=None, costReversal=None)
        else:
            assessment.update(financeRef=None, constraints=[], anomalyMetricRefs=[])
        value["work"].update(metrics=metrics, evidenceIds=[eid])
        value["result"] = {"kind": "DOMAIN_RESULT", "scenario": request["scenario"], "inputHash": digest(request),
            "snapshotRef": ctx.binding["snapshotRef"], "dataStatus": "MISSING" if assessment["quality"] == "UNAVAILABLE" else "READY",
            "metrics": metrics, "explanation": None, "semanticStatus": "NOT_RUN", "requiredGaps": gaps,
            "evidenceIds": [eid], "financeAssessment": None, "marketingAssessment": None,
            assessment_key(request["scenario"]): assessment}
        return value

    async def run(self, ctx, request, services):
        value = initial(ctx)
        for name in self.stages:
            nxt = await getattr(self, name)(ctx, request, services, value)
            value = validate_stage(ctx, self, value, nxt, name)
        return value["result"]
