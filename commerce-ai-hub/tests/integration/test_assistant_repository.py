from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest

from commerce_hub.foundation.clock import utcnow
from commerce_hub.foundation.errors import HubError


@pytest.fixture
def repo(seeded):
    from commerce_hub.modules.assistant.repository import AssistantRepository

    return AssistantRepository(seeded.db, seeded.store), seeded.scope


def begin(repo, key='key-1', **body):
    repository, scope = repo
    return repository.begin(scope, 'session-a', key, {'question': '年假几天', **body})


def test_same_key_reuses_result(repo):
    first = begin(repo)
    second = begin(repo)
    assert first['id'] == second['id']
    assert first['owner'] and not second['owner']


def test_same_key_different_body_conflict(repo):
    begin(repo)
    with pytest.raises(HubError, match='IDEMPOTENCY_CONFLICT'):
        begin(repo, question='库存多少')


def test_concurrent_claim_one_sender(repo):
    repository, _ = repo
    record = begin(repo)
    def claim(_):
        return repository.claim_model(record['id'], {'messages': []}, Decimal('0.01'), 'test-model', 'price-1')
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = list(pool.map(claim, range(2)))
    assert sum(c['owner'] for c in calls) == 1
    assert len({c['id'] for c in calls}) == 1


def test_clarification_session_binding_and_expiry(repo):
    repository, scope = repo
    record = begin(repo)
    token = repository.issue_clarification(record['id'], scope, 'session-a')
    with pytest.raises(HubError):
        repository.consume_clarification(token, scope, 'session-other', 'SA')
    continuation = repository.consume_clarification(token, scope, 'session-a', 'SA')
    assert continuation['clarification_count'] == 1
    with pytest.raises(HubError):
        repository.consume_clarification(token, scope, 'session-a', 'SA')
    from commerce_hub.infrastructure.assistant_models import AssistantRequestRecord
    record2 = begin(repo, 'key-2')
    token2 = repository.issue_clarification(record2['id'], scope, 'session-a')
    with repository.db.uow() as s:
        s.get(AssistantRequestRecord, record2['id']).clarification_expires_at = utcnow() - timedelta(seconds=1)
    with pytest.raises(HubError):
        repository.consume_clarification(token2, scope, 'session-a', 'SA')


def test_second_clarification_stops(repo):
    repository, scope = repo
    record = begin(repo)
    token = repository.issue_clarification(record['id'], scope, 'session-a')
    repository.consume_clarification(token, scope, 'session-a', 'SA')
    with pytest.raises(HubError, match='CLARIFICATION_EXHAUSTED'):
        repository.issue_clarification(record['id'], scope, 'session-a')


def test_per_minute_limits(repo):
    for i in range(10):
        begin(repo, str(i))
    with pytest.raises(HubError, match='ASSISTANT_RATE_LIMIT'):
        begin(repo, 'overflow')


def test_budget_and_unknown_no_resend(repo):
    repository, _ = repo
    record = begin(repo)
    with pytest.raises(HubError, match='CLASSIFIER_BUDGET_EXCEEDED'):
        repository.claim_model(record['id'], {}, Decimal('0.03'), 'model', 'price')
    call = repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    repository.mark_unknown(call['id'])
    again = repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    assert again['id'] == call['id']
    assert not again['owner']
    assert again['state'] == 'UNKNOWN'
    assert again['uncertain_cost'] == '0.010000'


def test_model_fallback_rate_limit(repo):
    repository, _ = repo
    for i in range(3):
        record = begin(repo, f'model-{i}')
        repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    fourth = begin(repo, 'model-4')
    with pytest.raises(HubError, match='CLASSIFIER_RATE_LIMIT'):
        repository.claim_model(fourth['id'], {}, Decimal('0.01'), 'model', 'price')


def test_missing_usage_keeps_hold_and_response(repo):
    from commerce_hub.infrastructure.artifacts import ArtifactRef
    repository, _ = repo
    record = begin(repo)
    call = repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    wire = {'envelope': {'output': {}}, 'usage': None, 'knownCost': None}
    settled = repository.settle_model(call['id'], wire)
    assert settled['state'] == 'UNKNOWN'
    assert settled['uncertain_cost'] == '0.010000'
    assert settled['reserved_cost'] == '0.000000'
    assert b'envelope' in repository.store.read(ArtifactRef(settled['response_ref'], settled['response_hash']))


def test_response_saved_before_settlement(repo, monkeypatch):
    from commerce_hub.foundation.clock import canonical, digest
    from commerce_hub.infrastructure.artifacts import ArtifactRef
    repository, _ = repo
    record = begin(repo)
    call = repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    wire = {'envelope': {'output': {}}, 'usage': {}, 'knownCost': None}
    def broken_uow():
        raise RuntimeError('DB_UNAVAILABLE')
    monkeypatch.setattr(repository.db, 'uow', broken_uow)
    with pytest.raises(RuntimeError, match='DB_UNAVAILABLE'):
        repository.settle_model(call['id'], wire)
    body = canonical(wire).encode()
    h = digest(body)
    assert repository.store.read(ArtifactRef('objects/' + h[:2] + '/' + h, h)) == body


def test_settlement_rejects_inconsistent_usage(repo):
    repository, _ = repo
    record = begin(repo)
    call = repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    settled = repository.settle_model(call['id'], {'usage': {'inputTokens': 1, 'outputTokens': 1, 'cachedInputTokens': 3}, 'knownCost': '0.001'})
    assert settled['state'] == 'UNKNOWN'
    assert settled['uncertain_cost'] == '0.010000'


def test_clarification_token_is_not_persisted_in_response(repo):
    from commerce_hub.infrastructure.assistant_models import AssistantRequestRecord
    from commerce_hub.infrastructure.artifacts import ArtifactRef
    repository, scope = repo
    record = begin(repo)
    token = repository.issue_clarification(record['id'], scope, 'session-a')
    repository.finish(record['id'], scope, 'session-a', {'status': 'NEEDS_INPUT', 'clarification': {'continuationToken': token, 'question': '选择店铺', 'options': []}})
    with repository.db.uow() as s:
        row = s.get(AssistantRequestRecord, record['id'])
        assert token.encode() not in repository.store.read(ArtifactRef(row.response_ref, row.response_hash))
    retry = repository.result(record['id'], scope, 'session-a')
    replacement = retry['clarification']['continuationToken']
    assert replacement and replacement != token
    assert repository.consume_clarification(replacement, scope, 'session-a', 'SA')['clarification_count'] == 1


def test_sent_call_recovery_keeps_unknown_hold(repo):
    repository, _ = repo
    record = begin(repo)
    call = repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    again = repository.claim_model(record['id'], {}, Decimal('0.01'), 'model', 'price')
    assert again['id'] == call['id']
    assert not again['owner']
    assert again['state'] == 'UNKNOWN'
    assert again['uncertain_cost'] == '0.010000'
    assert again['reserved_cost'] == '0.000000'


def test_private_result_roundtrip(repo):
    repository, scope = repo
    record = begin(repo)
    repository.finish(record['id'], scope, 'session-a', {'status': 'NO_EVIDENCE'})
    assert repository.result(record['id'], scope, 'session-a') == {'status': 'NO_EVIDENCE'}
