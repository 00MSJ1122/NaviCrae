from commerce_hub.modules.domain.scenarios.performance import PerformanceHandler
from commerce_hub.modules.domain.metrics.contribution import calculate_contribution
from commerce_hub.modules.domain.prepared import complete


class ContributionHandler(PerformanceHandler):
    stages = ("observe_finance", "assess_refund_cost", "calculate_contribution", "reconcile_scope", "prepare_evidence")
    work_key, prefix = "financeWork", "fin"

    async def observe_finance(self, ctx, request, services, previous):
        return await self.observe(ctx, request, services, previous, "observe_finance")

    async def assess_refund_cost(self, ctx, request, services, previous):
        return complete(previous, "assess_refund_cost", skipped=True)

    async def calculate_contribution(self, ctx, request, services, previous):
        return await self.calculate(ctx, request, services, previous, "calculate_contribution", calculate_contribution)

    async def reconcile_scope(self, ctx, request, services, previous):
        return complete(previous, "reconcile_scope", skipped=True)
