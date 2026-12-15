from commerce_hub.modules.domain.scenarios.performance import PerformanceHandler
from commerce_hub.modules.domain.metrics.advertising import aggregate_advertising
from commerce_hub.modules.domain.prepared import complete


class MarketingHandler(PerformanceHandler):
    stages = ("observe_channel", "calculate_funnel", "join_domain_facts", "evaluate_constraints", "prepare_evidence")
    work_key, prefix = "marketingWork", "ads"

    async def observe_channel(self, ctx, request, services, previous):
        return await self.observe(ctx, request, services, previous, "observe_channel")

    async def calculate_funnel(self, ctx, request, services, previous):
        return await self.calculate(ctx, request, services, previous, "calculate_funnel", aggregate_advertising)

    async def join_domain_facts(self, ctx, request, services, previous):
        return complete(previous, "join_domain_facts", skipped=True)

    async def evaluate_constraints(self, ctx, request, services, previous):
        return complete(previous, "evaluate_constraints", skipped=True)
