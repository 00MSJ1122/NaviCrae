from typing import Literal
from commerce_hub.contracts.performance import AdvertisingCaptureQuery, AnalysisCommand
from .performance_api import business_router


class AdvertisingCommand(AnalysisCommand):
    questionKind: Literal["ADS_FUNNEL_REPORT", "FUNNEL_CHANGE"]


def build_advertising_router(c):
    return business_router(c, "advertising", "ADS_OPERATIONS", AdvertisingCaptureQuery, AdvertisingCommand)
