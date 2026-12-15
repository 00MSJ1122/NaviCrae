"""Catch ordinary company questions falling into paid/unknown or live fact routes."""
import pytest
from commerce_hub.modules.assistant.classifier import classify_rules


@pytest.mark.parametrize('question',[
    '新员工账号怎么开', '员工账号怎么申请', '试用期多久', '转正需要什么材料',
    '退款权限上限多少钱', '公司发货时限多久', '餐补标准是多少',
    '制度参数P05当前值是什么', '新员工30/60/90天分别检查什么',
])
def test_ordinary_company_content_and_parameter_questions_reach_documents(question):
    result=classify_rules(question)
    assert result.route=='DOCUMENT_QA'
    assert not result.requires_model


@pytest.mark.parametrize(('question','route'),[
    ('SKU DRS-BK-L 库存还有多少','INVENTORY'),
    ('订单号 SO-20260901-000020 现在订单状态是什么','ORDER_STATUS'),
    ('帮新员工检查 SKU DRS-BK-L 库存，2026-09-01 至 2026-09-30','INVENTORY'),
    ('帮员工检查订单号 SO-20260901-000020 的物流信息','ORDER_STATUS'),
    ('员工账号下订单号 SO-20260901-000020 的物流信息','ORDER_STATUS'),
    ('我是试用期员工，帮我查订单号 SO-20260901-000020 的物流信息','ORDER_STATUS'),
    ('我是试用期员工，查 SKU DRS-BK-L 库存，2026-09-01 至 2026-09-30','INVENTORY'),
    ('我是刚转正的员工，查 SKU DRS-BK-L 库存，2026-09-01 至 2026-09-30','INVENTORY'),
])
def test_business_numbers_keep_existing_fact_tools(question,route):
    result=classify_rules(question)
    assert result.route==route and not result.requires_model


def test_explicit_new_policy_question_and_stock_still_require_intent_choice():
    result=classify_rules('查SKU DRS-BK-L库存和餐补标准是多少')
    assert result.route=='UNKNOWN' and not result.requires_model
    assert set(result.candidates)=={'INVENTORY','DOCUMENT_QA'}
