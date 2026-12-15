import copy
from datetime import timedelta
from commerce_hub.foundation.clock import utcnow
from commerce_hub.infrastructure.mysql import AgentTask, AnalysisRun
from commerce_hub.modules.analysis.runtime.task_executor import TaskExecutor


def domain_result(x, missing=False):
    return {
        "kind": "DOMAIN_RESULT",
        "scenario": "CX_KNOWLEDGE",
        "inputHash": __import__("commerce_hub.foundation.clock", fromlist=["digest"]).digest(
            x.cases[0]["request"]
        ),
        "snapshotRef": x.snapshot_ref,
        "dataStatus": "MISSING" if missing else "READY",
        "metrics": [],
        "explanation": None
        if missing
        else {
            "kind": "DOMAIN_EXPLANATION",
            "summary": "test-only domain explanation",
            "findings": [],
            "hypotheses": [],
            "limitations": [],
            "comparisonRefs": [],
            "recommendationNotes": [],
        },
        "semanticStatus": "NOT_RUN" if missing else "VALIDATED",
        "requiredGaps": [
            {
                "requirementId": "delivery",
                "kind": "FACT_DETAIL",
                "description": "missing",
                "required": True,
                "recoverableInSnapshot": False,
            }
        ]
        if missing
        else [],
        "evidenceIds": [],
        "cxAssessment": {
            "intent": "KNOWLEDGE_QA",
            "answerDisposition": "NEEDS_INPUT" if missing else "ANSWERED",
            "returnRuleResult": None,
            "policyIds": [],
            "ruleVersion": None,
            "requiredHumanRoles": [],
            "notices": ["test fixture only"],
            "evaluatedAt": "2026-11-12T00:00:00Z",
        },
    }


def test_expired_lease_reclaim_rejects_old_writer(analysis_pair):
    x = analysis_pair
    executor = TaskExecutor(x.db, x.store, x.settings)
    first = executor.claim_ready_task(x.domain_id)
    assert first is not None
    assert executor.claim_ready_task(x.domain_id) is None
    with x.db.uow() as s:
        original = s.get(AnalysisRun, x.analysis_id).deadline_at
        s.get(AgentTask, x.domain_id).lease_until = utcnow() - timedelta(seconds=1)
    again = executor.claim_ready_task(x.domain_id)
    assert again.binding["attempt"] == 2
    assert first.binding["leaseToken"] != again.binding["leaseToken"]
    assert executor.commit_domain(first, domain_result(x)) is False
    assert executor.commit_domain(again, domain_result(x)) is True
    with x.db.uow() as s:
        assert s.get(AnalysisRun, x.analysis_id).deadline_at == original
        assert s.get(AgentTask, x.review_id).state == "READY"


def test_missing_domain_skips_review_and_stops(analysis_pair):
    x = analysis_pair
    executor = TaskExecutor(x.db, x.store, x.settings)
    lease = executor.claim_ready_task()
    assert executor.commit_domain(lease, domain_result(x, missing=True))
    with x.db.uow() as s:
        assert s.get(AgentTask, x.review_id).state == "SKIPPED"
        assert s.get(AnalysisRun, x.analysis_id).state == "BLOCKED"


def test_deadline_and_attempt_limit_not_extended(analysis_pair):
    x = analysis_pair
    executor = TaskExecutor(x.db, x.store, x.settings)
    lease = executor.claim_ready_task()
    with x.db.uow() as s:
        s.get(AgentTask, x.domain_id).lease_until = utcnow() - timedelta(seconds=1)
        s.get(AnalysisRun, x.analysis_id).deadline_at = utcnow() - timedelta(seconds=1)
    assert executor.claim_ready_task() is None
    assert executor.commit_domain(lease, domain_result(x)) is False
    with x.db.uow() as s:
        assert s.get(AnalysisRun, x.analysis_id).state == "FAILED"


def test_heartbeat_requires_current_fence(analysis_pair):
    x = analysis_pair
    executor = TaskExecutor(x.db, x.store, x.settings)
    lease = executor.claim_ready_task()
    assert executor.heartbeat(lease)
    wrong = copy.deepcopy(lease)
    wrong.binding["leaseToken"] = "stale"
    assert not executor.heartbeat(wrong)


def test_binding_analysis_identity_cannot_be_replaced(analysis_pair):
    x = analysis_pair
    executor = TaskExecutor(x.db, x.store, x.settings)
    lease = executor.claim_ready_task()
    wrong = copy.deepcopy(lease)
    wrong.binding["analysisId"] = "00000000000000000000000000"
    assert not executor.heartbeat(wrong)
