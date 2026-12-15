from fastapi.testclient import TestClient
from sqlalchemy import select, func
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.infrastructure.mysql import Actor, AnalysisRun
from tests.integration.test_api_reports import client_for


def post(client, question, key='assistant-1', **extra):
    return client.post('/assistant/ask', json={'question': question, **extra}, headers={'Idempotency-Key': key})


def test_auth_origin_csrf_required(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    raw = TestClient(create_app(c), base_url=c.settings.allowed_origin)
    assert post(raw, '年假几天').status_code == 401
    client = client_for(c)
    client.headers.pop('X-CSRF-Token')
    assert post(client, '年假几天').status_code == 403


def test_cross_store_denied_before_model(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    assert post(client, '库存多少', storeId='SX').status_code == 403


def test_multi_store_needs_choice(seeded):
    with seeded.db.uow() as s:
        s.get(Actor, 'DEMO_A').store_ids = ['SA', 'SX']
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    response = post(client_for(c), 'SKU SKT-AT-NV-M 库存多少').json()
    assert response['status'] == 'NEEDS_INPUT'
    assert set(response['clarification']['options']) == {'SA', 'SX'}


def test_existing_intent_creates_analysis_once(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    # Explicit market/country/category must be present: no default first category.
    question = 'SYNTHETIC_MARKET US SYN_DEVICE 这个商品怎么保养？'
    first = post(client, question)
    assert first.status_code == 200
    assert first.json()['status'] == 'PENDING'
    again = post(client, question)
    assert again.json()['analysisId'] == first.json()['analysisId']
    with seeded.db.uow() as s:
        assert s.scalar(select(func.count()).select_from(AnalysisRun)) == 1


def test_missing_policy_context_not_invented(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    response = post(client_for(c), '这个商品怎么保养？').json()
    assert response['status'] == 'NEEDS_INPUT'
    assert response['analysisId'] is None
    assert '市场' in response['clarification']['question']


def test_connected_document_tool_reports_missing_company_material(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    response = post(client_for(c), '员工手册年假几天').json()
    assert response['status'] == 'NO_EVIDENCE'
    assert response['route'] == 'DOCUMENT_QA'
    assert '公司资料' in response['answer']


def test_single_clarification_and_session_binding(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    question = '这个商品怎么保养？'
    first = post(client, question).json()
    token = first['clarification']['continuationToken']
    other_session = client_for(c)
    assert post(other_session, question, 'other', continuationToken=token, clarificationAnswer='还是这个').status_code == 403
    second = post(client, question, 'second', continuationToken=token, clarificationAnswer='还是这个')
    assert second.json()['status'] == 'NO_EVIDENCE'
    assert second.json()['clarification'] is None


def test_selected_store_does_not_expand_analysis_scope(seeded):
    from commerce_hub.infrastructure.mysql import AnalysisSnapshot
    with seeded.db.uow() as s:
        s.get(Actor, 'DEMO_A').store_ids = ['SA', 'SX']
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    response = post(client_for(c), 'SYNTHETIC_MARKET US SYN_DEVICE 商品怎么保养？', storeId='SA')
    assert response.json()['status'] == 'PENDING'
    with seeded.db.uow() as s:
        run = s.get(AnalysisRun, response.json()['analysisId'])
        snapshot = s.get(AnalysisSnapshot, run.snapshot_id)
        assert snapshot.manifest_json['scope']['storeIds'] == ['SA']


def test_multiple_intents_can_choose_once(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    question = '订单 SYN-ORDER-30 到哪了，库存多少？'
    first = post(client, question).json()
    assert first['status'] == 'NEEDS_INPUT'
    second = post(client, question, 'choice', continuationToken=first['clarification']['continuationToken'], clarificationAnswer='订单状态').json()
    assert second['route'] == 'ORDER_STATUS'
    assert second['status'] != 'NEEDS_INPUT'


def test_mismatched_question_does_not_consume_clarification(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    question = '这个商品怎么保养？'
    first = post(client, question).json()
    token = first['clarification']['continuationToken']
    mismatch = post(client, '换成其他问题', 'mismatch', continuationToken=token, clarificationAnswer='US')
    assert mismatch.status_code == 409
    correct = post(client, question, 'correct', continuationToken=token, clarificationAnswer='SYNTHETIC_MARKET US SYN_DEVICE')
    assert correct.json()['status'] == 'PENDING'


def test_interrupted_classifier_recovers_through_public_retry(seeded, monkeypatch):
    from datetime import timedelta
    from decimal import Decimal
    from commerce_hub.foundation.clock import utcnow
    from commerce_hub.infrastructure.assistant_models import AssistantRequestRecord, AssistantModelCallRecord
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    def interrupted(record, *args):
        c.assistant.repository.claim_model(record['id'], {'providerMode': 'real-model'}, Decimal('0.01'), 'frozen-model', 'frozen-price')
        raise RuntimeError('SIMULATED_PROCESS_LOSS')
    monkeypatch.setattr(c.assistant.classifier, 'classify', interrupted)
    import pytest
    with pytest.raises(RuntimeError, match='SIMULATED_PROCESS_LOSS'):
        post(client, '看看这个事项', 'interrupted')
    active = post(client, '看看这个事项', 'interrupted')
    assert active.status_code == 409
    with seeded.db.uow() as s:
        request = s.scalar(select(AssistantRequestRecord))
        call = s.scalar(select(AssistantModelCallRecord))
        request.updated_at = utcnow() - timedelta(minutes=6)
        call.created_at = utcnow() - timedelta(minutes=6)
    recovered = post(client, '看看这个事项', 'interrupted')
    assert recovered.status_code == 200
    result = recovered.json()
    assert result['status'] == 'FAILED'
    assert result['usage']['uncertainCost'] == '0.010000'
    assert result['usage']['realProviderSends'] == 1 and not result['usage']['simulation']
    with seeded.db.uow() as s:
        call = s.scalar(select(AssistantModelCallRecord))
        assert call.state == 'UNKNOWN' and call.reserved_cost == '0.000000'
    assert post(client, '看看这个事项', 'interrupted').json() == result


def test_settled_call_interruption_preserves_known_charge(seeded, monkeypatch):
    from datetime import timedelta
    from decimal import Decimal
    from commerce_hub.foundation.clock import utcnow
    from commerce_hub.infrastructure.assistant_models import AssistantRequestRecord
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    def interrupted(record, *args):
        call = c.assistant.repository.claim_model(record['id'], {'providerMode': 'real-model'}, Decimal('0.01'), 'frozen-model', 'frozen-price')
        c.assistant.repository.settle_model(call['id'], {'usage': {'inputTokens': 3, 'outputTokens': 2, 'cachedInputTokens': 0}, 'knownCost': '0.002'})
        raise RuntimeError('LOST_AFTER_SETTLEMENT')
    monkeypatch.setattr(c.assistant.classifier, 'classify', interrupted)
    import pytest
    with pytest.raises(RuntimeError, match='LOST_AFTER_SETTLEMENT'):
        post(client, '看看这个事项', 'settled-loss')
    with seeded.db.uow() as s:
        s.scalar(select(AssistantRequestRecord)).updated_at = utcnow() - timedelta(minutes=6)
    # The call is recent: independent call timestamp protects the still-active owner.
    assert post(client, '看看这个事项', 'settled-loss').status_code == 409
    from commerce_hub.infrastructure.assistant_models import AssistantModelCallRecord
    with seeded.db.uow() as s:
        s.scalar(select(AssistantModelCallRecord)).created_at = utcnow() - timedelta(minutes=6)
    recovered = post(client, '看看这个事项', 'settled-loss').json()
    assert recovered['status'] == 'FAILED'
    assert recovered['usage']['knownCost'] == '0.002000'
    assert recovered['usage']['uncertainCost'] == '0.000000'
    assert recovered['usage']['realProviderSends'] == 1


def test_unknown_question_replay_label_and_action_no_send(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    unknown = post(client, '看看这个事项').json()
    assert unknown['usage']['simulation'] and unknown['usage']['realProviderSends'] == 0
    action = post(client, '帮我退款', 'action').json()
    assert action['status'] == 'NO_EVIDENCE'
    assert action['usage']['realProviderSends'] == 0
