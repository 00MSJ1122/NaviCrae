import asyncio
import copy
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AgentTask, AnalysisRun, KnowledgeDocument


def client_for(c, name="support-a"):
    client = TestClient(create_app(container=c), base_url=c.settings.allowed_origin)
    response = client.post(
        "/auth/login",
        json={"username": name, "password": "synthetic-test-password"},
        headers={"Origin": c.settings.allowed_origin},
    )
    assert response.status_code == 200
    client.headers.update({"Origin": c.settings.allowed_origin, "X-CSRF-Token": response.json()["csrfToken"]})
    return client


def run_all(c):
    for _ in range(3):
        if not asyncio.run(c.executor.execute()):
            return
    raise AssertionError("more than fixed two-node work")


def test_post_duplicate_and_async_result_contract(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    req = seeded.cases[0]["request"]
    h = {"Idempotency-Key": "same-submit"}
    first = client.post("/analyses", json=req, headers=h)
    assert first.status_code == 202
    aid = first.json()["analysisId"]
    assert client.get("/analyses/" + aid + "/result").status_code == 409
    again = client.post("/analyses", json=req, headers=h)
    assert again.status_code == 409 and again.json()["error"]["existingAnalysisId"] == aid
    changed = copy.deepcopy(req)
    changed["parameters"]["question"] = "different question"
    conflict = client.post("/analyses", json=changed, headers=h)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    with seeded.db.uow() as s:
        assert s.scalar(select(func.count()).select_from(AnalysisRun)) == 1
        assert s.scalar(select(func.count()).select_from(AgentTask)) == 2
    run_all(c)
    result = client.get("/analyses/" + aid + "/result")
    assert result.status_code == 200
    body = result.json()
    assert (
        body["state"] == "DEGRADED"
        and body["providerMode"] == "replay"
        and body["aiVerified"] is False
        and body["answer"] is None
    )
    assert body["usageSummary"]["realProviderSends"] == 0 and body["evidenceRefs"]
    eid = body["evidenceRefs"][0]["evidenceId"]
    source = client.get("/analyses/" + aid + "/evidence/" + eid)
    assert source.status_code == 200 and source.json()["text"]
    assert (
        client.get(
            "/analyses/" + aid + "/result", headers={"If-None-Match": result.headers["etag"]}
        ).status_code
        == 304
    )


def test_scope_and_current_source_revocation_override_etag(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    a = client_for(c)
    response = a.post(
        "/analyses", json=seeded.cases[0]["request"], headers={"Idempotency-Key": "source-read"}
    )
    aid = response.json()["analysisId"]
    run_all(c)
    result = a.get("/analyses/" + aid + "/result")
    eid = result.json()["evidenceRefs"][0]["evidenceId"]
    b = client_for(c, "support-b")
    assert b.get("/analyses/" + aid + "/result").status_code == 403
    assert b.get("/analyses/" + aid + "/evidence/" + eid).status_code == 403
    with seeded.db.uow() as s:
        s.scalar(select(KnowledgeDocument).where(KnowledgeDocument.document_id == "SYN-FAQ")).revoked = True
    denied = a.get("/analyses/" + aid + "/result", headers={"If-None-Match": result.headers["etag"]})
    assert denied.status_code == 403 and set(denied.json()) == {"error"}
    assert a.get("/analyses/" + aid + "/evidence/" + eid).status_code == 403


def test_parameter_errors_and_action_boundary_have_distinct_codes(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    assert (
        client.post("/analyses", json={"bad": True}, headers={"Idempotency-Key": "invalid"}).status_code
        == 400
    )
    assert client.post("/proposals", json={"action": "refund"}).status_code == 422
    denied = client.post(
        "/analyses", json=seeded.cases[-1]["request"], headers={"Idempotency-Key": "wrong-store"}
    )
    assert denied.status_code == 403
    with seeded.db.uow() as s:
        assert s.scalar(select(func.count()).select_from(AnalysisRun)) == 0


def test_changed_candidate_cannot_use_old_review(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    aid = client.post(
        "/analyses", json=seeded.cases[0]["request"], headers={"Idempotency-Key": "candidate-test"}
    ).json()["analysisId"]
    asyncio.run(c.executor.execute())
    lease = c.executor.claim_ready_task()
    work = asyncio.run(c.reports.run_review(lease))
    work["candidate"]["draft"]["summary"] = "Changed after review"
    with pytest.raises(HubError, match="CANDIDATE_DIGEST_MISMATCH"):
        c.executor.commit_review(lease, work)
    with seeded.db.uow() as s:
        assert s.get(AnalysisRun, aid).state == "RUNNING"


def test_streamed_request_has_physical_body_limit(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)

    def chunks():
        yield b'{"blob":"' + b"a" * 600000
        yield b"b" * 600000 + b'"}'

    r = client.post(
        "/analyses",
        content=chunks(),
        headers={"Content-Type": "application/json", "Idempotency-Key": "streamed-size"},
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "REQUEST_SIZE_LIMIT"
