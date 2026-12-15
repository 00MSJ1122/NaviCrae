from commerce_hub.contracts.scenarios import assessment_key
from commerce_hub.bootstrap.releases import validate_contract


class DomainSemanticAdapter:
    def __init__(self, ctx, assembler, runner, evidence_sink):
        self.ctx, self.assembler, self.runner, self.evidence_sink = ctx, assembler, runner, evidence_sink

    async def explain_scenario(self, request):
        ctx = self.ctx
        if request["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            from commerce_hub.modules.intelligence.context.performance import fact_projection
            evidence = self.evidence_sink.contexts(ctx.binding["analysisId"], request["evidenceIds"], ctx.manifest)
            key = assessment_key(request["scenario"])
            facts, _ = fact_projection(request["parameters"], request[key],
                [ctx.metrics[r] for r in request["metricRefs"]], evidence, ctx.required_gaps)
            request = {**request, "metricRefs": [m["metricRef"] for m in facts["metrics"]], key: facts["assessment"]}
        validate_contract("ExplanationInput", request)
        evidence = self.evidence_sink.contexts(
            ctx.binding["analysisId"], request["evidenceIds"], ctx.manifest
        )
        metrics = [ctx.metrics[r] for r in request["metricRefs"]]
        _, model_request = self.assembler.assemble(
            ctx,
            request["parameters"],
            request.get(assessment_key(request["scenario"])),
            metrics,
            evidence,
        )
        binding = {
            "binding": ctx.binding,
            "operationKey": ctx.manifest["request"]["scenario"] + "-domain-explain",
            "round": 0,
            "ordinal": 1,
            "taskType": "DOMAIN_EXPLAIN",
        }
        envelope = await self.runner.generate(model_request, binding)
        return envelope["output"]
