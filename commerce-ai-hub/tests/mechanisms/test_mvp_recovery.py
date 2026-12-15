import asyncio
from datetime import timedelta
import pytest
from sqlalchemy import select
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.clock import utcnow
from commerce_hub.infrastructure.mysql import AnalysisRun, AgentTask, Actor
from commerce_hub.foundation.errors import HubError


def create(c, x, key, cid="D01"):
    request = next(item["request"] for item in x.cases if item["caseId"] == cid)
    return c.analyses.create(x.scope, request, key)["analysisId"]


@pytest.mark.parametrize("cid", ["D01", "D04"])
def test_worker_reclaim_recovers_saved_response_without_extra_send(seeded, monkeypatch, cid):
    x = seeded
    c = Container(x.settings, db=x.db, store=x.store)
    aid = create(c, x, "crash-response", cid)
    lease = c.executor.claim_ready_task()

    def interrupted(*args, **kwargs):
        raise RuntimeError("crash after response publication")

    monkeypatch.setattr(c.runner.ledger, "reconcile", interrupted)
    with pytest.raises(RuntimeError):
        asyncio.run(c.executor.execute(lease))
    with x.db.uow() as s:
        s.get(AgentTask, lease.binding["taskId"]).lease_until = utcnow() - timedelta(seconds=1)
    resumed = Container(x.settings, db=x.db, store=x.store)
    assert asyncio.run(resumed.executor.execute(lease.binding["taskId"]))
    assert asyncio.run(resumed.executor.execute())
    view = resumed.analyses.result(x.scope, aid)
    assert view["state"] == "DEGRADED" and view["usageSummary"]["realProviderSends"] == 0
    assert view["usageSummary"]["simulatedPhysical"] == 2
    assert next(t for t in view["traceSummary"] if t["role"] == "A09")["attempt"] == 2


def test_revocation_after_model_send_prevents_publication_and_old_read(seeded):
    x = seeded
    c = Container(x.settings, db=x.db, store=x.store)
    aid = create(c, x, "revoke-during-call")
    original = c.runner.gateway.generate

    async def revoke(request, binding):
        wire = await original(request, binding)
        with x.db.uow() as s:
            s.get(Actor, "DEMO_A").auth_epoch += 1
        return wire

    c.runner.gateway.generate = revoke
    asyncio.run(c.executor.execute())
    with x.db.uow() as s:
        row = s.get(AnalysisRun, aid)
        assert row.state == "FAILED" and row.result_ref is None
        review = s.scalar(select(AgentTask).where(AgentTask.analysis_id == aid, AgentTask.agent_id == "A08"))
        assert review.state == "SKIPPED"
    fresh = x.auth.resolve_scope(x.auth.login("support-a", "synthetic-test-password").token)
    with pytest.raises(HubError) as e:
        c.analyses.result(fresh, aid)
    assert e.value.status == 403


def test_expired_worker_cannot_return_business_payload(seeded):
    x = seeded
    c = Container(x.settings, db=x.db, store=x.store)
    aid = create(c, x, "deadline-stop")
    lease = c.executor.claim_ready_task()
    with x.db.uow() as s:
        s.get(AgentTask, lease.binding["taskId"]).lease_until = utcnow() - timedelta(seconds=1)
        s.get(AnalysisRun, aid).deadline_at = utcnow() - timedelta(seconds=1)
    assert c.executor.claim_ready_task() is None
    view = c.analyses.result(x.scope, aid)
    assert view["state"] == "FAILED" and view["answer"] is None and view["evidenceRefs"] == []
