import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select, func

from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.clock import utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor, FactRecord, WorkspaceRefresh
from commerce_hub.modules.integrations.workspace_refresh import INTERVAL, RETRY
from tests.integration.test_api_reports import client_for


def service(seeded):
    return Container(seeded.settings, seeded.db, seeded.store).workspace_refresh


def test_manual_refresh_is_durable_deduplicated_and_shared_after_restart(seeded):
    s = service(seeded)
    c = client_for(s.c)
    initial = c.get('/api/v1/workspace/snapshots').json()
    assert initial['completedAt'] is None and initial['intervalSeconds'] == 7200
    first = c.post('/api/v1/workspace/snapshots/refresh')
    assert first.status_code == 202
    again = c.post('/api/v1/workspace/snapshots/refresh').json()
    assert again['runId'] == first.json()['runId'] and again['state'] == 'PENDING'
    restarted = service(seeded)
    assert asyncio.run(restarted.tick()) is True
    finished = c.get('/api/v1/workspace/snapshots').json()
    assert finished['state'] == 'SUCCEEDED' and finished['completedAt']
    assert finished['runId'] == again['runId']
    assert asyncio.run(restarted.tick()) is False
    with s.c.db.uow() as session:
        row = session.scalar(select(WorkspaceRefresh))
        assert row.next_refresh_at - row.completed_at == INTERVAL


def test_refresh_claim_is_exclusive_and_reclaims_an_expired_manual_lease(seeded):
    s = service(seeded)
    s.request(seeded.scope)
    job = s.claim(seeded.scope)
    assert job and service(seeded).claim(seeded.scope) is None
    assert s.request(seeded.scope)['runId'] == job[1]
    with s.c.db.uow() as session:
        row = session.get(WorkspaceRefresh, job[0])
        row.lease_until = utcnow() - timedelta(seconds=1)
        row.next_refresh_at = utcnow() + INTERVAL
    replacement = service(seeded).claim(seeded.scope)
    assert replacement and replacement[1] != job[1]
    s.finish(job, seeded.scope)
    assert s.status(seeded.scope)['completedAt'] is None


def test_refresh_runs_when_due_and_failure_preserves_success_time(seeded, monkeypatch):
    s = service(seeded)
    s.request(seeded.scope)
    assert asyncio.run(s.tick())
    before = s.status(seeded.scope)['completedAt']
    assert asyncio.run(s.tick()) is False
    with s.c.db.uow() as session:
        row = session.scalar(select(WorkspaceRefresh))
        row.next_refresh_at = utcnow() - timedelta(seconds=1)
    # Fixture auto-runs are deliberately limited to explicitly requested work.
    monkeypatch.setattr(s, 'owner_scope', lambda viewer=None: seeded.scope)
    assert asyncio.run(s.tick()) is True
    scheduled = s.status(seeded.scope)
    assert scheduled['state'] == 'SUCCEEDED' and scheduled['trigger'] == 'scheduled'
    assert scheduled['completedAt'] != before
    assert asyncio.run(s.tick()) is False
    before = scheduled['completedAt']
    with s.c.db.uow() as session:
        session.scalar(select(WorkspaceRefresh)).next_refresh_at = utcnow() - timedelta(seconds=1)

    async def fail(*args):
        raise HubError('ERP_TRANSPORT_UNAVAILABLE', 503)

    monkeypatch.setattr(s, 'collect', fail)
    assert asyncio.run(s.tick())
    result = s.status(seeded.scope)
    assert result['state'] == 'FAILED' and result['completedAt'] == before
    assert result['errorCode'] == 'ERP_TRANSPORT_UNAVAILABLE'
    with s.c.db.uow() as session:
        row = session.scalar(select(WorkspaceRefresh))
        assert utcnow() < row.next_refresh_at < utcnow() + RETRY
    s.request(seeded.scope)
    assert s.status(seeded.scope)['state'] == 'PENDING'


def test_refresh_api_requires_session_csrf_and_analyst_role(seeded):
    s = service(seeded)
    client = client_for(s.c)
    assert client.post('/api/v1/workspace/snapshots/refresh', headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert client.post('/api/v1/workspace/snapshots/refresh', headers={'Origin': 'https://elsewhere.invalid'}).status_code == 403
    with s.c.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).roles = ['APPROVER']
    assert client.post('/api/v1/workspace/snapshots/refresh').status_code == 403
    client.cookies.clear()
    assert client.get('/api/v1/workspace/snapshots').status_code == 401


def test_whole_batch_publication_rolls_back_if_a_later_store_fails(seeded, monkeypatch):
    import json
    from commerce_hub.foundation.paths import ROOT
    from commerce_hub.modules.integrations import operations

    s = service(seeded)
    s.request(seeded.scope)
    job = s.claim(seeded.scope)
    bundle = json.loads((ROOT / 'fixtures/operations/demo.json').read_text('utf8'))
    original = operations.publish_operations
    calls = []

    def fail_second(c, scope, value, session=None):
        calls.append(value)
        if len(calls) == 2:
            raise HubError('ERP_TRANSPORT_UNAVAILABLE', 503)
        return original(c, scope, value, session)

    monkeypatch.setattr(operations, 'publish_operations', fail_second)
    staged = {'inventory': [], 'operations': [bundle, bundle], 'reviews': None, 'skus': []}
    with s.c.db.uow() as session:
        before = session.scalar(select(func.count()).select_from(FactRecord))
    with pytest.raises(HubError):
        s.publish(job, seeded.scope, staged)
    with s.c.db.uow() as session:
        assert session.scalar(select(func.count()).select_from(FactRecord)) == before
    assert s.status(seeded.scope)['completedAt'] is None
