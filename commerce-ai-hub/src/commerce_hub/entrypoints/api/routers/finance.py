from typing import Literal
from commerce_hub.contracts.performance import FinanceCaptureQuery, AnalysisCommand
from .performance_api import business_router


class FinanceCommand(AnalysisCommand):
    questionKind: Literal["FIN_REPORT", "CONTRIBUTION_DIAGNOSIS"]


def build_finance_router(c):
    return business_router(c, "finance", "CONTRIBUTION", FinanceCaptureQuery, FinanceCommand)
