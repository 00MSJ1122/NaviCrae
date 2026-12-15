import asyncio
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.infrastructure.mysql import GraphCheckpoint
from sqlalchemy import select


def rp_request(x, sku="SKU-A"):
    req = dict(x.cases[0]["request"])
    req["scenario"] = "REPLENISHMENT"
    req["currency"] = "CNY"
    req["skuIds"] = [sku]
    req["parameters"] = {
        "question": "为什么建议补货这个数量？",
        "language": "zh-CN",
        "horizonDays": 14,
        "safetyDays": 5,
        "baselineDays": 30,
        "groupBy": "SKU",
    }
    return req


def test_replenishment_graph_persists_numeric_evidence_and_review(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    created = c.analyses.create(x.scope, rp_request(x), "rp-graph-1")

    async def run():
        while await c.executor.execute():
            pass

    asyncio.run(run())
    view = c.analyses.result(x.scope, created["analysisId"])
    assert view["state"] == "DEGRADED"  # replay is never real AI
    assert view["scenario"] == "REPLENISHMENT"
    assert view["assessment"]["erp"]["dataAsOf"] == "2026-09-30T00:00:00+08:00"
    assert "事实数据截止 2026-09-30" in view["assessment"]["limitations"]
    metrics = {m["metricCode"]: m["value"] for m in view["metrics"]}
    assert metrics["RP_ORDER_QUANTITY"] == "20"
    assert metrics["RP_ORDER_AMOUNT"] == "1360.00"
    assert {t["role"] for t in view["traceSummary"]} == {"A03", "A08"}
    with x.db.uow() as s:
        rows = list(s.scalars(select(GraphCheckpoint)))
        assert rows
        assert all("synthetic-test-password" not in str(r.payload) for r in rows)


def test_quality_blocked_sku_never_creates_model_call(seeded):
    x = seeded
    c = Container(x.settings, x.db, x.store)
    created = c.analyses.create(x.scope, rp_request(x, "SKU-B"), "blocked-graph")
    asyncio.run(c.executor.execute())
    view = c.analyses.result(x.scope, created["analysisId"])
    assert view["state"] == "BLOCKED"
    assert view["usageSummary"]["logicalCalls"] == 0


def test_other_store_cannot_read_demo_inventory(seeded):
    from commerce_hub.foundation.errors import HubError

    x = seeded
    c = Container(x.settings, x.db, x.store)
    other = x.auth.resolve_scope(x.auth.login("support-b", "synthetic-test-password").token)
    with pytest.raises(HubError, match="SKU_SCOPE_DENIED"):
        c.analyses.create(other, rp_request(x), "cross-store")


def test_restart_reuses_completed_graph_nodes_and_persisted_model_response(seeded):
    from datetime import timedelta
    from commerce_hub.infrastructure.mysql import AgentTask
    from commerce_hub.foundation.clock import utcnow

    x = seeded
    c = Container(x.settings, x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "graph-restart")["analysisId"]
    lease = c.executor.claim_ready_task()
    first = asyncio.run(c.run_domain(lease))
    assert first["semanticStatus"] == "VALIDATED"
    with x.db.uow() as s:
        s.get(AgentTask, lease.binding["taskId"]).lease_until = utcnow() - timedelta(seconds=1)
    restarted = Container(x.settings, x.db, x.store)

    async def must_not_repeat(*args):
        raise AssertionError("completed rules node was run again")

    restarted.replenishment_handler.calculate_metrics = must_not_repeat

    async def finish():
        while await restarted.executor.execute():
            pass

    asyncio.run(finish())
    view = restarted.analyses.result(x.scope, aid)
    assert view["usageSummary"]["logicalCalls"] == 2
    assert view["state"] == "DEGRADED"


def test_checkpoint_cannot_be_loaded_with_another_thread(seeded):
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.modules.analysis.runtime.checkpointer import MySQLSaver

    x = seeded
    c = Container(x.settings, x.db, x.store)
    c.analyses.create(x.scope, rp_request(x), "graph-scope")
    lease = c.executor.claim_ready_task()
    with pytest.raises(HubError, match="GRAPH_SCOPE_DENIED"):
        MySQLSaver(x.db, x.settings, lease).get_tuple({"configurable": {"thread_id": "another-analysis"}})


def test_review_phase_has_a_durable_graph_checkpoint(seeded):
    from commerce_hub.modules.analysis.runtime.checkpointer import graph_thread

    x = seeded
    c = Container(x.settings, x.db, x.store)
    c.analyses.create(x.scope, rp_request(x), "review-checkpoint")
    asyncio.run(c.executor.execute())
    lease = c.executor.claim_ready_task()
    assert lease.agent_id == "A08"
    value = asyncio.run(c.run_review(lease))
    assert value["reviewOutcome"]["review"]["decision"] == "PASS"
    with x.db.uow() as s:
        rows = list(
            s.scalars(select(GraphCheckpoint).where(GraphCheckpoint.thread_id == graph_thread(lease.binding)))
        )
        assert len(rows) >= 3
    assert c.executor.commit_review(lease, value) is True


def test_restart_after_metrics_resumes_at_quality_without_recomputing(seeded):
    from datetime import timedelta
    from commerce_hub.foundation.clock import utcnow
    from commerce_hub.infrastructure.mysql import AgentTask

    x = seeded
    c = Container(x.settings, x.db, x.store)
    aid = c.analyses.create(x.scope, rp_request(x), "mid-graph-restart")["analysisId"]
    lease = c.executor.claim_ready_task()

    async def crash(*args):
        raise RuntimeError("simulated process exit before quality")

    c.replenishment_handler.assess_quality = crash
    with pytest.raises(RuntimeError, match="simulated process exit"):
        asyncio.run(c.run_domain(lease))
    with x.db.uow() as s:
        s.get(AgentTask, lease.binding["taskId"]).lease_until = utcnow() - timedelta(seconds=1)
    restarted = Container(x.settings, x.db, x.store)

    async def repeated(*args):
        raise AssertionError("completed metrics repeated")

    restarted.replenishment_handler.calculate_metrics = repeated

    async def finish():
        while await restarted.executor.execute():
            pass

    asyncio.run(finish())
    view = restarted.analyses.result(x.scope, aid)
    assert view["state"] == "DEGRADED"
    assert next(m["value"] for m in view["metrics"] if m["metricCode"] == "RP_ORDER_QUANTITY") == "20"
