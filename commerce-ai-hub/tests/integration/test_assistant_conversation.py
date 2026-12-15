from commerce_hub.bootstrap.container import Container
from tests.integration.test_api_reports import client_for
from tests.integration.test_assistant_api import post


def ask(client, question, key, previous=None):
    response = post(client, question, key, conversation=True, **({'previousRequestId': previous} if previous else {}))
    assert response.status_code == 200, response.text
    return response.json()


def test_several_short_replies_resolve_product_then_keep_it_for_followup(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, '我想查库存', 'conversation-1')
    assert first['status'] == 'NEEDS_INPUT'
    second = ask(client, 'Tee', 'conversation-2', first['requestId'])
    assert second['status'] == 'NEEDS_INPUT'
    assert len(second['facts']['productCandidates']) == 3
    third = ask(client, 'red', 'conversation-3', second['requestId'])
    assert third['status'] == 'NEEDS_INPUT'
    assert {p['sku'] for p in third['facts']['productCandidates']} == {'TEE-R-M', 'TEE-R-L'}
    fourth = ask(client, 'M', 'conversation-4', third['requestId'])
    assert fourth['status'] == 'ANSWERED'
    assert fourth['slots']['sku'] == 'TEE-R-M'
    fifth = ask(client, '那在途还有多少？', 'conversation-5', fourth['requestId'])
    assert fifth['status'] == 'ANSWERED'
    assert fifth['slots']['sku'] == 'TEE-R-M'
    restored = client.get('/assistant/conversations/' + fifth['requestId'])
    assert restored.status_code == 200, restored.text
    assert len(restored.json()['turns']) == 5
    assert [t['question'] for t in restored.json()['turns']] == ['我想查库存', 'Tee', 'red', 'M', '那在途还有多少？']


def test_new_topic_and_explicit_sku_replace_previous_subject(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, 'TEE-R-M 库存多少', 'inventory-first')
    changed = ask(client, 'TEE-R-L 库存多少', 'inventory-change', first['requestId'])
    assert changed['slots']['sku'] == 'TEE-R-L'
    topic = ask(client, '员工年假几天？', 'new-topic', changed['requestId'])
    assert topic['route'] == 'DOCUMENT_QA'
    assert topic['slots']['sku'] is None
    assert 'TEE' not in topic['contextQuestion']


def test_history_and_parent_are_bound_to_the_original_login(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    first = ask(client_for(c), 'TEE-R-M 库存多少', 'private')
    other_login = client_for(c)
    assert other_login.get('/assistant/conversations/' + first['requestId']).status_code == 403
    denied = post(other_login, '还有多少？', 'wrong-parent', previousRequestId=first['requestId'])
    assert denied.status_code == 403


def test_retry_does_not_append_or_requery_and_history_revalidates_sources(seeded):
    from commerce_hub.modules.integrations.inventory import fixture_bundle, bundle_version
    from commerce_hub.modules.integrations.scoped_replenishment import scoped_row
    from commerce_hub.modules.integrations.data_completion import save_completion

    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, 'TEE-R-L 库存多少', 'retry-stable')
    assert ask(client, 'TEE-R-L 库存多少', 'retry-stable') == first
    bundle = fixture_bundle(seeded.scope, ['SA'])
    context = {'storeId':'SA', 'warehouseId':'W1', 'dateFrom':'2026-11-01', 'dateTo':'2026-11-10', 'safetyDays':7}
    save_completion(c, seeded.scope, bundle, bundle_version(bundle, []), scoped_row(bundle, context, 'TEE-R-L'), {'unitCost':'0'}, '合同核实零价')
    assert client.get('/assistant/conversations/' + first['requestId']).status_code == 409


def test_real_conversation_uses_model_to_resolve_context_and_phrase_followup(seeded, monkeypatch):
    from decimal import Decimal
    from types import SimpleNamespace
    from commerce_hub.modules.assistant.model_classifier import ClassifierModel

    c = Container(seeded.settings, seeded.db, seeded.store)
    captured = []
    outputs = [
        {'route':'INVENTORY', 'slots':{}, 'score':0.98, 'contextQuestion':'查询 Tee 库存',
         'followupQuestions':{'product':'你要查 Tee 的哪种颜色和尺码？'}},
        {'route':'INVENTORY', 'slots':{'sku':'TEE-R-M'}, 'score':0.98,
         'contextQuestion':'查询 Tee red M 的库存', 'followupQuestions':{}},
    ]
    class Model:
        pricing_ref = 'test'
        def prepare_classifier(self, *args): return Decimal('0.001')
        def classifier_model_verified(self, wire): return True
        async def classify_json(self, messages, max_output_tokens):
            captured.append(messages)
            return {'envelope':{'output':outputs.pop(0)}, 'knownCost':'0.001',
                    'usage':{'inputTokens':1, 'outputTokens':1, 'cachedInputTokens':0}}
    c.assistant.classifier = ClassifierModel(c.assistant.repository, Model(),
        SimpleNamespace(provider_mode='real-model', model_id='test', assistant_classifier_enabled=True))
    client = client_for(c)
    first = ask(client, 'Tee 库存多少', 'model-one')
    assert first['clarification']['question'] == '你要查 Tee 的哪种颜色和尺码？'
    second = ask(client, 'TEE-R-M', 'model-two', first['requestId'])
    assert second['status'] == 'ANSWERED' and second['source'] == 'MODEL'
    assert len(captured) == 2 and 'TEE-R-M' in captured[1][1]['content']
    assert 'Tee 库存多少' in captured[1][1]['content']
