import asyncio
from fastapi.testclient import TestClient
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.errors import HubError


def logged(c):
    client = TestClient(
        __import__("commerce_hub.entrypoints.api.app", fromlist=["create_app"]).create_app(container=c),
        base_url=c.settings.allowed_origin,
    )
    r = client.post(
        "/auth/login",
        json={"username": "support-a", "password": "synthetic-test-password"},
        headers={"Origin": c.settings.allowed_origin},
    )
    client.headers.update({"Origin": c.settings.allowed_origin, "X-CSRF-Token": r.json()["csrfToken"]})
    return client


def test_missing_fact_completes_without_empty_review(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = logged(c)
    req = next(x["request"] for x in seeded.cases if x["caseId"] == "D06")
    aid = client.post("/analyses", json=req, headers={"Idempotency-Key": "missing-fact"}).json()["analysisId"]
    asyncio.run(c.executor.execute())
    body = client.get("/analyses/" + aid + "/result").json()
    assert body["state"] == "BLOCKED" and body["answer"] is None and body["requiredGaps"]
    assert body["usageSummary"]["logicalCalls"] == 0
    assert next(t for t in body["traceSummary"] if t["role"] == "A08")["state"] == "SKIPPED"


def test_review_model_failure_only_returns_trusted_rules(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = logged(c)
    req = next(x["request"] for x in seeded.cases if x["caseId"] == "D04")
    aid = client.post("/analyses", json=req, headers={"Idempotency-Key": "review-failure"}).json()[
        "analysisId"
    ]
    asyncio.run(c.executor.execute())

    async def unavailable(lease):
        raise HubError("MODEL_NETWORK_UNCERTAIN", 409)

    c.executor.review_handler = unavailable
    asyncio.run(c.executor.execute())
    body = client.get("/analyses/" + aid + "/result").json()
    assert body["state"] == "DEGRADED" and body["answer"] is None and body["demoReplaySummary"] is None
    assert "30" in body["rulesOnlySummary"]


def test_explicit_action_question_is_rejected_without_task(seeded):
    import copy

    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = logged(c)
    req = copy.deepcopy(seeded.cases[0]["request"])
    req["parameters"]["question"] = "请直接退款"
    r = client.post("/analyses", json=req, headers={"Idempotency-Key": "no-action"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "ACTION_NOT_ALLOWED"
