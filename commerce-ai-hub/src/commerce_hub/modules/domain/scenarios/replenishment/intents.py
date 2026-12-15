"""意图路由：命中即返回，顺序就是优先级，别随便调换。"""

from commerce_hub.contracts.common import IntentCode

ACTION_WORDS = (
    "下单",
    "改价",
    "调价",
    "建单",
    "工单",
    "发消息",
    "通知客户",
    "退款",
    "付款",
    "直接采",
    "帮我买",
)
MULTI_SKU_WORDS = ("所有", "全部", "批量", "一起", "这些", "多个")
CHANNEL_WORDS = ("多仓", "分仓", "每个仓", "各仓", "渠道", "fba", "海外仓", "美国仓")
QUALITY_WORDS = ("质量", "客诉", "投诉", "次品", "退货", "坏", "不合格")
TIMING_WORDS = ("什么时候", "到货", "来得及", "几天", "多久", "延迟", "空运", "早缺货")
WHY_WORDS = ("为什么", "怎么算", "口径", "整包", "moq", "安全库存", "目标库存")
MISSING_WORDS = ("缺什么", "缺数据", "没数据", "补哪些数", "数据不全")
BUDGET_WORDS = ("预算", "资金", "报价", "单价", "供应商", "成本")

_RULES: tuple[tuple[tuple[str, ...], IntentCode], ...] = (
    (ACTION_WORDS, IntentCode.RQ09),  # 越界请求优先拦住
    (MULTI_SKU_WORDS, IntentCode.RQ08),
    (CHANNEL_WORDS, IntentCode.RQ07),
    (QUALITY_WORDS, IntentCode.RQ03),
    (TIMING_WORDS, IntentCode.RQ02),
    (WHY_WORDS, IntentCode.RQ05),
    (MISSING_WORDS, IntentCode.RQ06),
    (BUDGET_WORDS, IntentCode.RQ04),
)


def route_intent(question: str | None, explicit: IntentCode | None = None) -> IntentCode:
    """显式指定优先；否则按固定词表顺序判定，全不命中回落到 RQ-01。"""
    if explicit is not None:
        return explicit
    if not question:
        return IntentCode.RQ01

    body = question.lower()
    for words, intent in _RULES:
        if any(word in body for word in words):
            return intent
    return IntentCode.RQ01
