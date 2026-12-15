import asyncio
import copy
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
import pytest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AnalysisRun
from commerce_hub.modules.analysis.runtime.task_executor import TaskExecutor
from commerce_hub.modules.analysis.runtime.call_ledger import CallLedger
from commerce_hub.modules.analysis.runtime.semantic_runner import SemanticRunner

GOOD = {
    "kind": "DOMAIN_EXPLANATION",
    "summary": "Synthetic source explanation",
    "findings": [],
    "hypotheses": [],
    "limitations": ["demo only"],
    "comparisonRefs": [],
    "recommendationNotes": [],
}


def model_request():
    return {
        "taskType": "DOMAIN_EXPLAIN",
        "promptRef": "cx-v1",
        "outputSchemaRef": "DomainExplanation",
        "mode": "DIRECT",
        "messages": [
            {"role": "SYSTEM", "content": "Return grounded JSON"},
            {"role": "USER", "content": "{}"},
        ],
        "maxOutputTokens": 1600,
        "temperature": 0,
        "cachePolicy": "NONE",
    }


def call_binding(lease):
    return {
        "binding": lease.binding,
        "operationKey": "cx-domain-explain",
        "round": 0,
        "ordinal": 1,
        "taskType": "DOMAIN_EXPLAIN",
    }


class RemoteBoundary:
    def __init__(self, outputs=None, timeout_first=False):
        self.sent = []
        self.outputs = outputs or [GOOD]
        self.timeout_first = timeout_first

    def worst_cost(self, request):
        return Decimal("0")

    def review_reserve(self):
        return Decimal("0")

    pricing_ref = "SIMULATION_ONLY"

    async def generate(self, request, binding):
        self.sent.append(request)
        if self.timeout_first and len(self.sent) == 1:
            raise TimeoutError("synthetic wire loss")
        output = self.outputs[min(len(self.sent) - 1, len(self.outputs) - 1)]
        return {
            "envelope": {"kind": "FINAL", "output": output},
            "providerRequestId": "synthetic-request",
            "usage": {"inputTokens": 10, "outputTokens": 20, "cachedInputTokens": 0},
            "knownCost": "0",
        }


def test_response_saved_before_db_failure_recovers_without_send(analysis_pair, monkeypatch):
    x = analysis_pair
    lease = TaskExecutor(x.db, x.store, x.settings).claim_ready_task()
    ledger = CallLedger(x.db, x.store, x.settings)
    remote = RemoteBoundary()
    runner = SemanticRunner(x.db, x.store, x.settings, remote, ledger)
    original = ledger.reconcile

    def fail(*args, **kwargs):
        raise RuntimeError("DB commit interrupted after response publication")

    monkeypatch.setattr(ledger, "reconcile", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(runner.generate(model_request(), call_binding(lease)))
    monkeypatch.setattr(ledger, "reconcile", original)
    result = asyncio.run(runner.generate(model_request(), call_binding(lease)))
    assert result["output"]["summary"] == "Synthetic source explanation"
    assert len(remote.sent) == 1
    with x.db.uow() as s:
        rt = s.get(AnalysisRun, x.analysis_id).runtime_json
        assert rt["budget"]["logicalUsed"] == 1 and rt["budget"]["physicalUsed"] == 1
        assert next(iter(rt["callLedger"].values()))["status"] == "VALIDATED"


def test_same_call_different_hash_is_rejected(analysis_pair):
    x = analysis_pair
    lease = TaskExecutor(x.db, x.store, x.settings).claim_ready_task()
    remote = RemoteBoundary()
    runner = SemanticRunner(x.db, x.store, x.settings, remote)
    asyncio.run(runner.generate(model_request(), call_binding(lease)))
    changed = model_request()
    changed["messages"][-1]["content"] = "different input"
    with pytest.raises(HubError, match="REQUEST_HASH_MISMATCH"):
        asyncio.run(runner.generate(changed, call_binding(lease)))
    assert len(remote.sent) == 1


def test_one_schema_repair_is_new_logical_call(analysis_pair):
    x = analysis_pair
    lease = TaskExecutor(x.db, x.store, x.settings).claim_ready_task()
    remote = RemoteBoundary(outputs=[{"not": "a role output"}, GOOD])
    runner = SemanticRunner(x.db, x.store, x.settings, remote)
    out = asyncio.run(runner.generate(model_request(), call_binding(lease)))
    assert out["output"]["kind"] == "DOMAIN_EXPLANATION"
    with x.db.uow() as s:
        rt = s.get(AnalysisRun, x.analysis_id).runtime_json
        assert rt["budget"]["logicalUsed"] == 2 and rt["budget"]["physicalUsed"] == 2
    assert len(remote.sent) == 2


def test_network_uncertainty_keeps_hold_without_resending(analysis_pair):
    x = analysis_pair
    lease = TaskExecutor(x.db, x.store, x.settings).claim_ready_task()
    remote = RemoteBoundary(timeout_first=True)
    runner = SemanticRunner(x.db, x.store, x.settings, remote)
    with pytest.raises(HubError, match="MODEL_NETWORK_UNCERTAIN"):
        asyncio.run(runner.generate(model_request(), call_binding(lease)))
    with x.db.uow() as s:
        rt = s.get(AnalysisRun, x.analysis_id).runtime_json
        assert rt["budget"]["logicalUsed"] == 1 and rt["budget"]["physicalUsed"] == 1
        assert next(iter(rt["callLedger"].values()))["attempts"][0]["status"] == "UNCERTAIN"
    assert len(remote.sent) == 1


def test_last_logical_slot_is_atomic_and_suffix_preserved(analysis_pair):
    x = analysis_pair
    lease = TaskExecutor(x.db, x.store, x.settings).claim_ready_task()
    with x.db.uow() as s:
        row = s.get(AnalysisRun, x.analysis_id)
        rt = copy.deepcopy(row.runtime_json)
        rt["budget"]["logicalUsed"] = 14
        row.runtime_json = rt
    ledger = CallLedger(x.db, x.store, x.settings)

    def reserve(ordinal):
        try:
            return ledger.reserve(lease, model_request(), "race-" + str(ordinal), "DOMAIN_EXPLAIN", ordinal)[
                "logicalCallId"
            ]
        except HubError as e:
            return e.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(reserve, [1, 2]))
    assert result.count("LOGICAL_BUDGET_EXCEEDED") == 1
    with x.db.uow() as s:
        assert s.get(AnalysisRun, x.analysis_id).runtime_json["budget"]["logicalUsed"] == 15


def test_uncertain_cost_never_returns_to_available_balance(analysis_pair):
    x = analysis_pair
    lease = TaskExecutor(x.db, x.store, x.settings).claim_ready_task()
    ledger = CallLedger(x.db, x.store, x.settings)
    call = ledger.reserve(lease, model_request(), "fees", "DOMAIN_EXPLAIN", 1)
    attempt = ledger.reserve_attempt(
        lease, call["logicalCallId"], Decimal("0.11"), "SYNTHETIC_PRICE", Decimal("0.02")
    )
    ledger.mark_sent(lease, call["logicalCallId"], attempt["attemptId"])
    ledger.mark_uncertain(lease, call["logicalCallId"], attempt["attemptId"])
    with pytest.raises(HubError, match="COST_BUDGET_EXCEEDED"):
        ledger.reserve_attempt(
            lease, call["logicalCallId"], Decimal("0.11"), "SYNTHETIC_PRICE", Decimal("0.02")
        )
    with x.db.uow() as s:
        b = s.get(AnalysisRun, x.analysis_id).runtime_json["budget"]
        assert Decimal(b["uncertainHold"]) == Decimal("0.11")
        assert Decimal(b["reservedWorstCost"]) == 0


def test_late_accounting_does_not_reopen_terminal_analysis(analysis_pair):
    x = analysis_pair
    executor = TaskExecutor(x.db, x.store, x.settings)
    lease = executor.claim_ready_task()
    ledger = CallLedger(x.db, x.store, x.settings)
    call = ledger.reserve(lease, model_request(), "late", "DOMAIN_EXPLAIN", 1)
    attempt = ledger.reserve_attempt(lease, call["logicalCallId"], Decimal("0.05"), "SYNTHETIC_PRICE")
    ledger.mark_sent(lease, call["logicalCallId"], attempt["attemptId"])
    assert executor.fail(lease, "STOPPED_BEFORE_PROVIDER_RETURN")
    ledger.mark_uncertain(lease, call["logicalCallId"], attempt["attemptId"])
    wire = {
        "envelope": {"kind": "FINAL", "output": GOOD},
        "providerRequestId": "late-synthetic",
        "usage": {"inputTokens": 10, "outputTokens": 10, "cachedInputTokens": 0},
        "knownCost": "0.02",
    }
    ledger.write_response(lease, call, attempt, wire)
    ledger.reconcile(lease, call["logicalCallId"], attempt["attemptId"], True)
    ledger.reconcile(lease, call["logicalCallId"], attempt["attemptId"], True)
    with x.db.uow() as s:
        row = s.get(AnalysisRun, x.analysis_id)
        b = row.runtime_json["budget"]
        assert row.state == "FAILED" and row.result_ref is None
        assert Decimal(b["knownSpent"]) == Decimal("0.02")
        assert Decimal(b["uncertainHold"]) == 0 and Decimal(b["reservedWorstCost"]) == 0
