import asyncio
import copy
from datetime import timedelta
from decimal import Decimal
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.clock import utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AnalysisRun, AgentTask, Actor, FactRecord
from commerce_hub.modules.analysis.runtime.call_ledger import CallLedger
from commerce_hub.modules.analysis.runtime.semantic_runner import SemanticRunner
from commerce_hub.modules.analysis.runtime.task_executor import TaskExecutor
from commerce_hub.modules.intelligence.gateway.chat_json import ChatJsonGateway
from tests.integration.test_gateway_ledger import model_request, call_binding, GOOD
from tests.integration.test_api_reports import client_for, run_all
from tests.integration.test_erp_source_guard import setup_erp


def test_local_model_limit_never_counts_as_physical_send(analysis_pair, monkeypatch):
    x = analysis_pair
    lease = TaskExecutor(x.db, x.store, x.settings).claim_ready_task()
    seen = []
    s = Settings(
        _env_file=None,
        provider_mode="real-model",
        artifact_root=x.settings.artifact_root,
        model_base_url="https://synthetic.invalid/v1",
        model_id="synthetic",
        model_api_key="test",
        model_context_token_cap=100,
        model_input_price="1",
        model_output_price="2",
        pricing_ref="test",
        model_bound_confirmed=True,
    )

    def send(req):
        seen.append(1)
        return httpx.Response(500)

    g = ChatJsonGateway(s, client=httpx.AsyncClient(transport=httpx.MockTransport(send)))
    monkeypatch.setattr(g, "verified", lambda: True)
    runner = SemanticRunner(x.db, x.store, x.settings, g)
    with pytest.raises(HubError, match="MODEL_CONTEXT_LIMIT"):
        asyncio.run(runner.generate(model_request(), call_binding(lease)))
    assert seen == []
    with x.db.uow() as tx:
        rt = tx.get(AnalysisRun, x.analysis_id).runtime_json
        assert not any(p["sentAt"] for c in rt["callLedger"].values() for p in c["attempts"])
        assert Decimal(rt["budget"]["reservedWorstCost"]) == Decimal(rt["budget"]["uncertainHold"]) == 0


@pytest.mark.parametrize("kind", ["RESPONSE_SAVED", "SENT_NO_RESPONSE", "RESERVED_ONLY", "REVOKED_RESPONSE"])
def test_stopped_recovery_accounts_without_resend_or_reopening(analysis_pair, kind):
    x = analysis_pair
    ex = TaskExecutor(x.db, x.store, x.settings)
    lease = ex.claim_ready_task()
    ledger = CallLedger(x.db, x.store, x.settings)
    call = ledger.reserve(lease, model_request(), "stop-recovery", "DOMAIN_EXPLAIN", 1)
    attempt = ledger.reserve_attempt(lease, call["logicalCallId"], Decimal("0.05"), "test-price")
    if kind != "RESERVED_ONLY":
        ledger.mark_sent(lease, call["logicalCallId"], attempt["attemptId"])
    if kind in {"RESPONSE_SAVED", "REVOKED_RESPONSE"}:
        ledger.write_response(
            lease,
            call,
            attempt,
            {
                "envelope": {"kind": "FINAL", "output": GOOD},
                "knownCost": "0.02",
                "usage": {"inputTokens": 1, "outputTokens": 1, "cachedInputTokens": 0},
            },
        )
    deadline = utcnow() - timedelta(seconds=1)
    with x.db.uow() as s:
        s.get(AnalysisRun, x.analysis_id).deadline_at = deadline
        s.get(AgentTask, x.domain_id).lease_until = deadline
        if kind == "REVOKED_RESPONSE":
            s.get(Actor, "DEMO_A").enabled = False
    assert ex.claim_ready_task() is None
    assert ex.claim_ready_task() is None
    with x.db.uow() as s:
        a = s.get(AnalysisRun, x.analysis_id)
        b = a.runtime_json["budget"]
        assert a.state == "FAILED" and a.deadline_at == deadline
        assert Decimal(b["reservedWorstCost"]) == 0
        assert Decimal(b["knownSpent"]) == (
            Decimal("0.02") if "RESPONSE" in kind and kind != "SENT_NO_RESPONSE" else 0
        )
        assert Decimal(b["uncertainHold"]) == (Decimal("0.05") if kind == "SENT_NO_RESPONSE" else 0)


def test_revoked_session_cannot_receive_delayed_knowledge(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    token = client.cookies.get("hub_session")

    async def search(*args):
        c.auth.logout(token)
        return {"hits": [{"text": "private reference"}]}

    c.external_knowledge.search = search
    r = client.post("/knowledge/search", json={"query": "订单字段"})
    assert r.status_code == 401 and "private reference" not in r.text


def test_revoked_session_is_rechecked_after_origin_before_body_or_304(seeded):
    c, request, data = setup_erp(seeded)

    async def collect(*args):
        return data

    c.origin.collector = collect
    from tests.integration.test_erp_mapping import profile

    c.origin.profile_loader = lambda: profile()
    out = c.analyses.create(seeded.scope, request, "delayed-session")
    asyncio.run(c.executor.execute(out["taskId"]))
    client = client_for(c)
    aid = out["analysisId"]
    result = client.get("/analyses/" + aid + "/result")
    eid = result.json()["evidenceRefs"][0]["evidenceId"]
    for path in ["/analyses/" + aid + "/result", "/analyses/" + aid + "/evidence/" + eid]:
        client = client_for(c)
        token = client.cookies.get("hub_session")

        async def guard(*args):
            c.auth.logout(token)

        c.origin.check = guard
        r = client.get(path, headers={"If-None-Match": result.headers["etag"]})
        assert r.status_code == 401 and set(r.json()) == {"error"}


def test_changed_source_configuration_cannot_relabel_old_report(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    aid = client.post(
        "/analyses", json=seeded.cases[0]["request"], headers={"Idempotency-Key": "mode-switch"}
    ).json()["analysisId"]
    run_all(c)
    object.__setattr__(c.settings, "source_mode", "erp-readonly")
    r = client.get("/analyses/" + aid + "/result")
    assert r.status_code == 409 and r.json()["error"]["code"] == "ANALYSIS_MODE_MISMATCH"


def test_long_erp_fact_evidence_still_blocks_for_missing_delivery(seeded):
    from sqlalchemy import delete
    from commerce_hub.modules.integrations.adapters.teaching_erp.pull import publish
    from tests.integration.test_erp_mapping import profile

    c, request, data = setup_erp(seeded)
    with c.db.uow() as s:
        s.execute(delete(FactRecord).where(FactRecord.source_system == "TEACHING_ERP"))
    data = copy.deepcopy(data)
    data["products"][0]["description"] = "商品事实说明" * 1200
    publish(c.db, c.store, seeded.scope, data)

    async def fresh(*args):
        return data

    c.origin.collector = fresh
    c.origin.profile_loader = lambda: profile()
    out = c.analyses.create(seeded.scope, request, "long-erp")
    asyncio.run(c.executor.execute(out["taskId"]))
    client = client_for(c)
    r = client.get("/analyses/" + out["analysisId"] + "/result")
    assert r.status_code == 200 and r.json()["state"] == "BLOCKED"
    assert r.json()["stopReason"] == "REQUIRED_ORDER_FACT_MISSING"
    eid = r.json()["evidenceRefs"][0]["evidenceId"]
    evidence = client.get("/analyses/" + out["analysisId"] + "/evidence/" + eid)
    assert evidence.status_code == 200 and len(evidence.json()["text"]) > 4000


def test_late_response_is_picked_up_automatically_after_terminal(analysis_pair):
    x = analysis_pair
    ex = TaskExecutor(x.db, x.store, x.settings)
    lease = ex.claim_ready_task()
    ledger = CallLedger(x.db, x.store, x.settings)
    call = ledger.reserve(lease, model_request(), "late-auto", "DOMAIN_EXPLAIN", 1)
    attempt = ledger.reserve_attempt(lease, call["logicalCallId"], Decimal("0.05"), "test-price")
    ledger.mark_sent(lease, call["logicalCallId"], attempt["attemptId"])
    ex.fail(lease, "STOPPED")
    ledger.write_response(
        lease,
        call,
        attempt,
        {
            "envelope": {"kind": "FINAL", "output": GOOD},
            "knownCost": "0.02",
            "usage": {"inputTokens": 1, "outputTokens": 1, "cachedInputTokens": 0},
        },
    )
    assert ex.claim_ready_task() is None
    assert ex.claim_ready_task() is None
    with x.db.uow() as s:
        a = s.get(AnalysisRun, x.analysis_id)
        b = a.runtime_json["budget"]
        assert a.state == "FAILED" and a.stop_reason == "STOPPED"
        assert Decimal(b["knownSpent"]) == Decimal("0.02")
        assert Decimal(b["reservedWorstCost"]) == Decimal(b["uncertainHold"]) == 0
