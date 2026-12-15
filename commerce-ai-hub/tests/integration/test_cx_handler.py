import asyncio
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.clock import digest
from commerce_hub.infrastructure.mysql import AnalysisRun, AgentTask


def setup_case(x, cid):
    from commerce_hub.foundation.clock import new_id
    from commerce_hub.bootstrap.settings import ROOT
    import json

    req = next(c["request"] for c in x.cases if c["caseId"] == cid)
    ref = x.snapshots.freeze(req, x.scope, x.settings.release_id)
    aid, did, rid = new_id(), new_id(), new_id()
    runtime = json.loads((ROOT / "assets/contracts/initial-runtime.json").read_text(encoding="utf-8"))
    with x.db.uow() as s:
        s.add(
            AnalysisRun(
                id=aid,
                actor_id=x.scope.actor_id,
                tenant_id=x.scope.tenant_id,
                environment=x.scope.environment,
                scope_hash=x.scope.to_wire()["scopeHash"],
                auth_epoch=x.scope.auth_epoch,
                request_hash=digest(req),
                key_hash=digest(aid),
                snapshot_id=ref["snapshotId"],
                capability_release_id=x.settings.release_id,
                provider_mode="replay",
                state="PENDING",
                runtime_json=runtime,
            )
        )
        s.flush()
        s.add_all(
            [
                AgentTask(
                    id=did,
                    analysis_id=aid,
                    plan_version=1,
                    node_key="cx-domain",
                    agent_id="A09",
                    task_type="DOMAIN",
                    mode="DIRECT",
                    state="READY",
                ),
                AgentTask(
                    id=rid,
                    analysis_id=aid,
                    plan_version=1,
                    node_key="cx-review",
                    agent_id="A08",
                    task_type="REVIEW",
                    mode="DIRECT",
                    state="PENDING",
                ),
            ]
        )
    container = Container(x.settings, db=x.db, store=x.store)
    return container, container.executor.claim_ready_task(did), aid


@pytest.mark.parametrize(
    "cid,state,disposition",
    [
        ("D01", "READY", "ANSWERED"),
        ("D03", "READY", "ANSWERED"),
        ("D04", "READY", "CONDITIONAL"),
        ("D05", "READY", "REVIEW_REQUIRED"),
        ("D07", "READY", "CONDITIONAL"),
        ("D08", "READY", "CONDITIONAL"),
        ("D09", "READY", "REVIEW_REQUIRED"),
        ("D06", "MISSING", "NEEDS_INPUT"),
        ("D10", "MISSING", "NEEDS_INPUT"),
        ("D11", "INVALID", "REVIEW_REQUIRED"),
    ],
)
def test_unique_handler_all_intents_and_required_gaps(seeded, cid, state, disposition):
    c, lease, aid = setup_case(seeded, cid)
    result = asyncio.run(c.run_domain(lease))
    assert result["dataStatus"] == state
    assert result["cxAssessment"]["answerDisposition"] == disposition
    assert result["cxAssessment"]["intent"] == next(
        x["request"]["parameters"]["intent"] for x in seeded.cases if x["caseId"] == cid
    )
    with seeded.db.uow() as s:
        budget = s.get(AnalysisRun, aid).runtime_json["budget"]
        assert budget["physicalUsed"] == (1 if state == "READY" else 0)
    if state == "READY":
        assert result["semanticStatus"] == "VALIDATED" and result["evidenceIds"]
    else:
        assert result["explanation"] is None and result["requiredGaps"]


def test_context_never_sends_identity_lease_or_gold(seeded):
    c, lease, aid = setup_case(seeded, "D04")
    result = asyncio.run(c.run_domain(lease))
    import json
    from commerce_hub.infrastructure.artifacts import ArtifactRef

    with seeded.db.uow() as s:
        call = next(iter(s.get(AnalysisRun, aid).runtime_json["callLedger"].values()))
        frozen = json.loads(seeded.store.read(ArtifactRef(call["frozenRequestRef"], call["requestHash"])))
    body = json.dumps(frozen["modelRequest"], ensure_ascii=False)
    for word in [
        "leaseToken",
        "authorizationEpoch",
        "caseId",
        "expected",
        "password",
        "api_key",
        "callLedger",
    ]:
        assert word not in body
    assert "ageDays" in body and result["metrics"][0]["value"] == "30"


def test_bad_evidence_claim_cannot_become_semantically_valid(seeded):
    c, lease, aid = setup_case(seeded, "D01")

    class BadRemote:
        pricing_ref = "SIMULATION"

        def worst_cost(self, r):
            return 0

        def review_reserve(self):
            return 0

        async def generate(self, r, b):
            return {
                "envelope": {
                    "kind": "FINAL",
                    "output": {
                        "kind": "DOMAIN_EXPLANATION",
                        "summary": "已批准退款999元",
                        "findings": [
                            {
                                "kind": "EVIDENCE",
                                "claimId": "x",
                                "text": "不存在的条款",
                                "evidenceIds": ["00000000000000000000000000"],
                            }
                        ],
                        "hypotheses": [],
                        "limitations": [],
                        "comparisonRefs": [],
                        "recommendationNotes": [],
                    },
                },
                "providerRequestId": "bad-synthetic",
                "usage": {"inputTokens": 0, "outputTokens": 0, "cachedInputTokens": 0},
                "knownCost": "0",
            }

    c.runner.gateway = BadRemote()
    result = asyncio.run(c.run_domain(lease))
    assert result["semanticStatus"] == "INCOMPLETE" and result["explanation"] is None


def test_same_task_recovery_keeps_evidence_and_model_call(seeded):
    c, lease, aid = setup_case(seeded, "D04")
    first = asyncio.run(c.run_domain(lease))
    again = asyncio.run(c.run_domain(lease))
    assert first["evidenceIds"] == again["evidenceIds"]
    assert first["metrics"] == again["metrics"]
    with seeded.db.uow() as s:
        rt = s.get(AnalysisRun, aid).runtime_json
        assert rt["budget"]["physicalUsed"] == 1
        assert rt["sharedSteps"]["cx-return-rule"]["phase"] == "READY"


def test_source_revoke_after_explanation_stops_before_review(seeded):
    from sqlalchemy import select
    from commerce_hub.infrastructure.mysql import KnowledgeDocument

    c, lease, aid = setup_case(seeded, "D01")
    original = c.run_domain

    async def revoke_after_explanation(task):
        result = await original(task)
        with seeded.db.uow() as s:
            s.scalar(
                select(KnowledgeDocument).where(KnowledgeDocument.document_id == "SYN-FAQ")
            ).revoked = True
        return result

    c.executor.domain_handler = revoke_after_explanation
    asyncio.run(c.executor.execute(lease))
    with seeded.db.uow() as s:
        assert s.get(AnalysisRun, aid).state == "FAILED"
        review = s.scalar(select(AgentTask).where(AgentTask.analysis_id == aid, AgentTask.agent_id == "A08"))
        assert review.state == "SKIPPED"
