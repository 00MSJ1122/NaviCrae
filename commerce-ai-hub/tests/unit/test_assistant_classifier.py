import pytest
from pydantic import ValidationError


def classify(question):
    from commerce_hub.modules.assistant.classifier import classify_rules

    return classify_rules(question)


def test_order_status_is_not_return_guidance():
    result = classify('SYN-ORDER-30 现在物流到哪了？订单状态是什么？')
    assert result.route == 'ORDER_STATUS'
    assert result.slots.order_number == 'SYN-ORDER-30'
    assert result.slots.sku is None
    assert result.score >= 0.8
    assert not result.requires_model


def test_inventory_sku_not_order():
    result = classify('SKU SKT-AT-NV-M 在 SA 仓还有多少库存？')
    assert result.route == 'INVENTORY'
    assert result.slots.sku == 'SKT-AT-NV-M'
    assert result.slots.warehouse == 'SA'
    assert result.slots.order_number is None
    assert result.slots.sources['sku'] == 'EXPLICIT_LABEL'


@pytest.mark.parametrize('question', ['员工手册里年假有几天？', '补货审批流程是怎样的？', '报销怎么申请？'])
def test_handbook_and_process(question):
    assert classify(question).route == 'DOCUMENT_QA'


def test_multi_intent_needs_clarification():
    result = classify('订单 SYN-ORDER-30 到哪了，SKU SKT-AT-NV-M 还有多少库存？')
    assert result.route == 'UNKNOWN'
    assert set(result.candidates) == {'ORDER_STATUS', 'INVENTORY'}
    assert 'MULTIPLE_INTENTS' in result.reasons
    assert not result.requires_model


def test_fullwidth_and_ambiguous_identifier():
    result = classify('订单号：ＳＹＮ－ＯＲＤＥＲ－３０，状态是什么？')
    assert result.slots.order_number == 'SYN-ORDER-30'
    assert classify('看看 ABC-DEF-GHI').slots.order_number is None
    assert classify('看看 ABC-DEF-GHI').requires_model


@pytest.mark.parametrize('question', ['帮我退款', '发送给客户', '请创建工单', 'issue a refund'])
def test_no_action_routes(question):
    result = classify(question)
    assert result.route == 'UNKNOWN'
    assert 'ACTION_NOT_ALLOWED' in result.reasons
    assert not result.requires_model


@pytest.mark.parametrize(('question', 'route'), [('这单能退吗？', 'RETURN_GUIDANCE'), ('美国站商品合规要求？', 'COMPLIANCE_CHECK'), ('这个产品怎么保养？', 'PRODUCT_FAQ')])
def test_existing_knowledge_routes(question, route):
    assert classify(question).route == route


def test_slots_do_not_invent_scope_or_dates():
    result = classify('上个月 SKU SKT-AT-NV-M 库存多少？')
    assert result.slots.store_id is None
    assert result.slots.date_expression == '上个月'
    assert result.slots.date_from is None


def test_request_contract_rejects_extra_fields_and_blank():
    from commerce_hub.contracts.assistant import AskRequest

    with pytest.raises(ValidationError):
        AskRequest(question=' ', actorId='OTHER')
    with pytest.raises(ValidationError):
        AskRequest(question=' ')
    with pytest.raises(ValidationError):
        AskRequest(question=42)
    assert AskRequest(question='年假几天？').question == '年假几天？'


@pytest.mark.parametrize('question', ['把所有商品列出来', '查询全部商品', '商品列表', '有哪些商品', 'list all products'])
def test_explicit_product_directory(question):
    result = classify(question)
    assert result.route == 'PRODUCT_LIST'
    assert result.slots.all_products and not result.requires_model


@pytest.mark.parametrize('question', ['所有商品库存', '查全部商品可用量', '所有商品在途还有多少'])
def test_all_product_inventory_uses_inventory_route(question):
    result = classify(question)
    assert result.route == 'INVENTORY' and result.slots.all_products
    assert not result.requires_model


def test_listing_pages_and_sizes_are_bounded_host_fields():
    result = classify('所有商品，第 3 页，每页 50 条')
    assert (result.slots.page, result.slots.page_size) == (3, 50)
    assert classify('全部商品，每页 500 条').slots.page_size == 20
    assert not classify('SKU TEE-R-M 库存').slots.all_products
