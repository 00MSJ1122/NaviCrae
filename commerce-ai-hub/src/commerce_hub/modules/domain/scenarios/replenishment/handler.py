from pydantic import TypeAdapter
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from commerce_hub.modules.domain.scenarios.replenishment.evaluator import (
    Evaluation,
    QualityGate,
    evaluate,
    evaluate_quality,
)
from commerce_hub.modules.domain.scenarios.replenishment.intents import route_intent
from commerce_hub.modules.domain.metrics.replenishment import first_shortage_day, DailyRow
from types import SimpleNamespace
from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.contracts.common import SnapshotMode
from commerce_hub.modules.domain.replenishment_ports import SnapshotRef
from commerce_hub.modules.domain.replenishment_snapshot import _to_snapshot
from commerce_hub.modules.domain.scenarios.replenishment.calculator import ReplenishmentRules


class ReplenishmentHandler:
    stages = ("observe_snapshot", "route_intent", "calculate_metrics", "assess_quality", "form_candidate")

    def rules(self):
        return ReplenishmentRules(source=None, runner=None, settings=SimpleNamespace(ERP_BASE_URL=""))

    async def observe_snapshot(self, ctx, data, services, work):
        fact = services.snapshot_reader.read_fact(ctx.manifest["facts"][0], ctx.manifest["scope"])
        return {"fact": fact}

    async def route_intent(self, ctx, data, services, work):
        return {**work, "intent": route_intent(data["parameters"]["question"], None)}

    async def calculate_metrics(self, ctx, data, services, work):
        snap = _to_snapshot(work["fact"])
        daily = self.rules()._project(snap)
        inp = snap.to_case_input()
        inp["firstShortageDay"] = first_shortage_day(daily) if daily else snap.first_shortage_day
        return {
            **work,
            "daily": TypeAdapter(list[DailyRow]).dump_python(daily, mode="json"),
            "evaluation": TypeAdapter(Evaluation).dump_python(evaluate(inp), mode="json"),
        }

    async def assess_quality(self, ctx, data, services, work):
        return {
            **work,
            "quality": TypeAdapter(QualityGate).dump_python(
                evaluate_quality(work["fact"].get("quality")), mode="json"
            ),
        }

    async def form_candidate(self, ctx, data, services, work):
        factref = ctx.manifest["facts"][0]
        fact = work["fact"]
        snap = _to_snapshot(fact)
        b = ctx.binding
        ref = SnapshotRef(
            b["snapshotRef"]["snapshotId"],
            b["snapshotRef"]["manifestHash"],
            datetime.fromisoformat(ctx.manifest["dataAsOf"].replace("Z", "+00:00")),
            SnapshotMode.FIXTURE if ctx.manifest["sourceMode"] == "fixture" else SnapshotMode.LIVE,
            ctx.manifest["sourceMode"],
        )
        result = self.rules().build_result(
            snap,
            ref,
            work["intent"],
            TypeAdapter(list[DailyRow]).validate_python(work["daily"]),
            TypeAdapter(Evaluation).validate_python(work["evaluation"]),
            TypeAdapter(QualityGate).validate_python(work["quality"]),
        )
        rv = result.model_dump(mode="json")
        source_ref = {
            "kind": "FACT",
            "sourceSystem": factref["sourceSystem"],
            "sourceId": factref["sourceId"],
            "sourceVersion": factref["sourceVersion"],
            "contentHash": factref["contentHash"],
            "locator": "sku",
        }
        eid = services.evidence_sink.register(
            __import__("commerce_hub.contracts.analysis", fromlist=["TaskLease"]).TaskLease(
                b, "A03", "DOMAIN"
            ),
            source_ref,
            canonical(fact).encode(),
        )
        metrics = []
        selected = [
            ("RP_AVAILABLE", snap.available, "piece"),
            ("RP_TARGET", snap.target, "piece"),
            ("RP_NET_GAP", rv["action"]["draftQuantity"], "piece"),
            ("RP_ORDER_QUANTITY", rv["action"]["draftQuantity"], "piece"),
            ("RP_ORDER_AMOUNT", rv["action"]["draftAmount"], rv["action"]["currency"]),
        ]
        # Net gap is computed before MOQ/pack rounding; keep that distinction in evidence.
        for metric in rv["metrics"]:
            if metric["code"] in {"replenishment.netGap"}:
                selected[2] = ("RP_NET_GAP", metric["value"], "piece")
        for code, value, unit in selected:
            if value is None:
                continue
            number = Decimal(str(value))
            rounded = number.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            metric_value = rounded if rounded != number else number
            metrics.append(
                {
                    "metricRef": "rp:" + b["analysisId"] + ":" + code,
                    "metricCode": code,
                    "value": format(metric_value, "f"),
                    "unit": unit,
                    "window": data["window"],
                    "grouping": {"storeId": factref["storeId"], "skuId": snap.sku, "warehouseId": None},
                    "status": "PARTIAL" if rounded != number else "COMPLETE",
                    "ruleVersion": "replenishment-v1",
                    "evidenceIds": [eid],
                }
            )
        blocked = rv["quality"]["blocked"]
        status = rv["dataStatus"]
        if blocked:
            status = "MISSING"
        gaps = [
            {
                "requirementId": "rp." + str(g["code"]),
                "kind": "FACT_DETAIL",
                "description": g.get("detail") or str(g["code"]),
                "required": True,
                "recoverableInSnapshot": False,
            }
            for g in rv["gaps"]
        ]
        if blocked:
            gaps.append(
                {
                    "requirementId": "rp.quality",
                    "kind": "FACT_DETAIL",
                    "description": "QUALITY_BLOCKED",
                    "required": True,
                    "recoverableInSnapshot": False,
                }
            )
        value = {
            "kind": "DOMAIN_RESULT",
            "scenario": "REPLENISHMENT",
            "inputHash": digest(data),
            "snapshotRef": b["snapshotRef"],
            "dataStatus": status,
            "metrics": metrics,
            "explanation": None,
            "semanticStatus": "NOT_RUN",
            "requiredGaps": gaps,
            "evidenceIds": [eid],
            "replenishmentAssessment": rv,
        }

        return {**work, "result": value}

    async def prepare(self, ctx, data, services):
        work = {}
        for name in self.stages:
            work = await getattr(self, name)(ctx, data, services, work)
        return work["result"]

    async def run(self, ctx, data, services):
        from commerce_hub.modules.domain.explainer import explain_prepared

        return await explain_prepared(ctx, data, services, await self.prepare(ctx, data, services))
