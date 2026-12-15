import asyncio
from decimal import Decimal
from types import SimpleNamespace

from commerce_hub.modules.assistant.classifier import classify_rules


class Repository:
    def __init__(self):
        self.calls = 0
        self.unknown = False
        self.settled = False

    def claim_model(self, *args):
        self.calls += 1
        return {'id': 'call-1', 'owner': self.calls == 1, 'state': 'UNKNOWN' if self.unknown else 'SENT'}

    def settle_model(self, call_id, wire):
        self.settled = True
        return {'state': 'SUCCEEDED', 'known_cost': wire['knownCost'], 'uncertain_cost': '0'}

    def mark_unknown(self, call_id):
        self.unknown = True
        return {'known_cost': '0', 'uncertain_cost': '0.001'}


class Gateway:
    pricing_ref = 'test-price'
    def __init__(self, output=None, cost=Decimal('0.001'), error=None):
        self.output = output or {'route': 'DOCUMENT_QA', 'slots': {}, 'score': 0.9}
        self.cost, self.error, self.sends = cost, error, 0

    def prepare_classifier(self, messages, max_tokens):
        return self.cost

    def classifier_model_verified(self, wire):
        return wire.get('actualModel') == 'test-model'

    async def classify_json(self, messages, max_output_tokens):
        self.sends += 1
        if self.error:
            raise self.error
        return {'envelope': {'output': self.output}, 'knownCost': '0.001', 'actualModel': 'test-model',
                'usage': {'inputTokens': 12, 'outputTokens': 12, 'cachedInputTokens': 0}}


def runner(gateway=None):
    from commerce_hub.modules.assistant.model_classifier import ClassifierModel
    repo = Repository()
    gateway = gateway or Gateway()
    settings = SimpleNamespace(provider_mode='real-model', model_id='test-model', assistant_classifier_enabled=True)
    return ClassifierModel(repo, gateway, settings), repo, gateway


def classify(model, text):
    return asyncio.run(model.classify({'id': 'req-1'}, text, classify_rules(text)))


def test_high_score_skips_provider():
    model, repo, gateway = runner()
    result, usage = classify(model, '年假几天？')
    assert result.route == 'DOCUMENT_QA' and gateway.sends == repo.calls == 0


def test_strict_route_and_slots_validation():
    model, repo, gateway = runner(Gateway({'route': 'DELETE_EVERYTHING', 'slots': {}, 'score': 1.0}))
    result, _ = classify(model, '看看这个事项')
    assert result.route == 'UNKNOWN'
    assert repo.settled  # billed responses are settled even if output is invalid


def test_budget_prevents_send():
    model, repo, gateway = runner(Gateway(cost=Decimal('0.03')))
    result, usage = classify(model, '看看这个事项')
    assert gateway.sends == repo.calls == 0
    assert 'CLASSIFIER_BUDGET_EXCEEDED' in result.reasons


def test_timeout_keeps_unknown_no_retry():
    model, repo, gateway = runner(Gateway(error=TimeoutError()))
    result, usage = classify(model, '看看这个事项')
    assert repo.unknown and gateway.sends == 1
    result, usage = classify(model, '看看这个事项')
    assert gateway.sends == 1


def test_sent_protocol_failure_reports_unknown_hold():
    from commerce_hub.foundation.errors import HubError
    model, repo, gateway = runner(Gateway(error=HubError('MODEL_HTTP_ERROR', 502)))
    result, usage = classify(model, '看看这个事项')
    assert repo.unknown and gateway.sends == 1
    assert usage['uncertainCost'] == '0.001'
    assert usage['realProviderSends'] == 1
    assert result.route == 'UNKNOWN'


def test_model_confidence_cannot_grant_store():
    model, repo, gateway = runner(Gateway({'route': 'INVENTORY', 'slots': {'storeId': 'SECRET', 'sku': 'HIDDEN'}, 'score': 1.0}))
    result, _ = classify(model, '看看这个事项')
    assert result.route == 'UNKNOWN'
    assert result.slots.store_id is None


def test_valid_model_classification_preserves_only_question_slots():
    model, repo, gateway = runner(Gateway({'route': 'INVENTORY', 'slots': {'sku': 'SKT-AT-NV-M'}, 'score': 0.9}))
    result, usage = classify(model, 'SKU SKT-AT-NV-M 帮忙看看余量')
    assert result.route == 'INVENTORY' and result.source == 'MODEL'
    assert result.slots.sku == 'SKT-AT-NV-M'
    assert usage['knownCost'] == '0.001'


def test_partial_model_identifiers_are_not_executed():
    cases = [('orderNumber', 'ORD-123', 'Please check ORD-1234'),
             ('sku', 'TEE-R', 'Look up XTEE-R'),
             ('warehouse', 'WH-1', 'Check WH-12')]
    for slot, partial, question in cases:
        model, repo, gateway = runner(Gateway({'route': 'ORDER_STATUS', 'slots': {slot: partial}, 'score': 0.99}))
        result, usage = classify(model, question)
        assert result.route == 'UNKNOWN'
        assert 'CLASSIFIER_UNGROUNDED_SLOT' in result.reasons
        assert repo.settled and usage['knownCost'] == '0.001'


def test_wrong_provider_model_not_accepted():
    class WrongModel(Gateway):
        async def classify_json(self, *args):
            wire = await super().classify_json(*args)
            wire['actualModel'] = 'another'
            return wire
    model, _, _ = runner(WrongModel())
    result, _ = classify(model, '看看这个事项')
    assert result.route == 'UNKNOWN'


def test_replay_explicit_simulation():
    from commerce_hub.modules.intelligence.gateway.chat_json import ReplayGateway
    from commerce_hub.modules.assistant.model_classifier import ClassifierModel
    model = ClassifierModel(Repository(), ReplayGateway(), SimpleNamespace(provider_mode='replay', model_id='test', assistant_classifier_enabled=True))
    result, usage = classify(model, '看看这个事项')
    assert result.route == 'UNKNOWN' and usage['simulation'] is True
    assert usage['realProviderSends'] == 0


def test_approved_deepseek_alias_is_accepted(tmp_path):
    from commerce_hub.bootstrap.settings import Settings
    from commerce_hub.modules.intelligence.gateway.deepseek import DeepSeekGateway
    from commerce_hub.modules.assistant.model_classifier import ClassifierModel
    settings = Settings(_env_file=None, provider_mode='real-model', artifact_root=tmp_path, model_id='deepseek-v4-flash')
    gateway = DeepSeekGateway(settings)
    assert gateway.classifier_model_verified({'actualModel': 'deepseek-flash'})
    assert not gateway.classifier_model_verified({'actualModel': 'unrelated'})
    # Strict gateway behavior remains the default for other providers.
    from commerce_hub.modules.intelligence.gateway.chat_json import ChatJsonGateway
    assert not ChatJsonGateway(settings).classifier_model_verified({'actualModel': 'deepseek-flash'})
    assert ClassifierModel is not None


def test_gateway_classifier_public_adapter_bounds(seeded=None):
    # Test interface independently; integration uses transport fixtures for real gateway.
    from commerce_hub.modules.intelligence.gateway.chat_json import ChatJsonGateway
    assert callable(getattr(ChatJsonGateway, 'prepare_classifier', None))
    assert callable(getattr(ChatJsonGateway, 'classify_json', None))


def test_conversation_model_runs_for_clear_question_and_normalizes_followup_array():
    model, repo, gateway = runner(Gateway({'route':'INVENTORY','slots':{},'score':0.6,
        'contextQuestion':'查商品库存', 'followupQuestions':['你要查哪家店铺？','你要查哪款商品？']}))
    result, _ = asyncio.run(model.classify({'id':'req-1'}, '查商品库存', classify_rules('查商品库存'),
        context={'previousTurns':[], 'authorizedStores':[]}))
    assert gateway.sends == 1 and result.source == 'MODEL'
    assert result.route == 'INVENTORY'
    assert set(result.followup_questions) == {'store','product'}


def test_context_rephrasing_cannot_invent_identifiers():
    model, _, _ = runner(Gateway({'route':'INVENTORY','slots':{},'score':0.99,
        'contextQuestion':'查询 SKU HIDDEN-ITEM 库存', 'followupQuestions':{}}))
    result, _ = asyncio.run(model.classify({'id':'req-1'}, '查商品库存', classify_rules('查商品库存'),
        context={'previousTurns':[], 'authorizedStores':[]}))
    assert result.source == 'RULE'
    assert 'CLASSIFIER_UNGROUNDED_SLOT' in result.reasons


def test_clear_all_product_query_skips_model_even_in_real_conversation():
    model, repo, gateway = runner()
    result, _ = asyncio.run(model.classify({'id': 'req-1'}, '把所有商品列出来',
        classify_rules('把所有商品列出来'), context={'previousTurns': [], 'authorizedStores': []}))
    assert result.route == 'PRODUCT_LIST' and result.slots.all_products
    assert gateway.sends == repo.calls == 0


def test_model_cannot_expand_query_to_all_products_or_invent_pages():
    for slots in ({'allProducts': True}, {'page': 5}, {'pageSize': 50}):
        model, _, _ = runner(Gateway({'route': 'INVENTORY', 'slots': slots, 'score': 0.99}))
        result, _ = classify(model, '看看这个事项')
        assert result.route == 'UNKNOWN' and not result.slots.all_products
        assert 'CLASSIFIER_UNGROUNDED_SLOT' in result.reasons
