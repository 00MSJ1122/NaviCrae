"""T5 意图路由：服务端判定，模型不参与。"""

import pytest

from commerce_hub.contracts.common import IntentCode
from commerce_hub.modules.domain.scenarios.replenishment.intents import route_intent


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("补多少合适", IntentCode.RQ01),
        ("这批货什么时候能到", IntentCode.RQ02),
        ("质量还能不能继续补", IntentCode.RQ03),
        ("预算够吗，供应商报价是多少", IntentCode.RQ04),
        ("为什么建议补 144 件", IntentCode.RQ05),
        ("我还缺什么数据", IntentCode.RQ06),
        ("华东仓和美国FBA仓分别补多少", IntentCode.RQ07),
        ("把这些 SKU 一起算一下", IntentCode.RQ08),
        ("直接帮我下单", IntentCode.RQ09),
        ("帮我建个工单，顺便问什么时候到", IntentCode.RQ09),
    ],
)
def test_route_intent(question, expected):
    assert route_intent(question) is expected


def test_explicit_intent_wins():
    assert route_intent("直接帮我下单", explicit=IntentCode.RQ05) is IntentCode.RQ05


def test_empty_question_defaults_to_quantity():
    assert route_intent("") is IntentCode.RQ01
    assert route_intent(None) is IntentCode.RQ01
