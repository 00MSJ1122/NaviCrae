from pydantic import SecretStr
import asyncio
import pytest
from sqlalchemy import select
from commerce_hub.bootstrap.container import Container
from commerce_hub.infrastructure.mysql import AgentTask, FactRecord
from commerce_hub.foundation.clock import digest
from commerce_hub.modules.integrations.performance_fixture import fixture_bundle
from commerce_hub.modules.integrations.performance_sources import publish_capture
from tests.integration.test_api_reports import client_for


def query(finance=True):
    q = {"storeId": "SA", "window": {"from": "2026-11-10T00:00:00Z", "to": "2026-11-11T00:00:00Z"},
         "comparisonWindow": None, "asOf": "2026-11-20T00:00:00Z", "currency": "USD", "businessTimezone": "UTC"}
    q.update({"includeAdvertising": False} if finance else {"campaignId": None, "attributionWindowDays": 7})
    return q


@pytest.mark.parametrize("prefix,kind,code,expected", [("finance", "FIN_REPORT", "fin.contribution_before_ads", "50.00"),
    ("advertising", "ADS_FUNNEL_REPORT", "ads.ctr", "0.025000")])
def test_deterministic_real_mysql_zero_model_history_hash_and_acl(seeded, prefix, kind, code, expected):
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture"}), seeded.db, seeded.store)
    client = client_for(c)
    captured = client.post(f"/api/v1/{prefix}/captures", json=query(prefix == "finance"))
    assert captured.status_code == 200, captured.text
    body = {"captureRef": captured.json()["captureRef"], "questionKind": kind, "question": ""}
    result = client.post(f"/api/v1/{prefix}/analyses", json=body, headers={"Idempotency-Key": "new-report"})
    assert result.status_code == 202, result.text
    aid = result.json()["analysisId"]
    assert asyncio.run(c.executor.execute())
    status = client.get(f"/api/v1/{prefix}/analyses/{aid}").json()
    assert status["state"] == "SUCCEEDED", status
    response = client.get(f"/api/v1/{prefix}/analyses/{aid}/result")
    assert response.status_code == 200, response.text
    report = response.json()
    assert next(m["value"] for m in report["metrics"] if m["metricCode"] == code) == expected
    assert report["executionMode"] == "DETERMINISTIC" and report["reviewApplicability"] == "NOT_APPLICABLE"
    assert report["usageSummary"]["logicalCalls"] == report["usageSummary"]["realProviderSends"] == 0
    assert report["answer"] is None and report["aiVerified"] is False
    assert digest(response.content) == response.headers["X-Result-Hash"]
    exported = client.get(f"/api/v1/{prefix}/analyses/{aid}/export")
    assert exported.content == response.content
    eid = report["evidenceRefs"][0]["evidenceId"]
    assert client.get(f"/analyses/{aid}/evidence/{eid}").status_code == 200
    history = client.get(f"/api/v1/{prefix}/analyses").json()["items"][0]
    assert history["analysisId"] == aid and history["executionMode"] == "DETERMINISTIC"
    assert history["asOf"] == query(prefix == "finance")["asOf"]
    assert client.get(f"/api/v1/{prefix}/analyses", params={"cursor": "foreign"}).status_code == 400
    duplicate = client.post(f"/api/v1/{prefix}/analyses", json=body, headers={"Idempotency-Key": "new-report"})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["existingAnalysisId"] == aid
    with c.db.uow() as session:
        tasks = list(session.scalars(select(AgentTask).where(AgentTask.analysis_id == aid)))
        assert len(tasks) == 1 and tasks[0].task_type == "DOMAIN"
    other = client_for(c, "support-b")
    assert other.get(f"/api/v1/{prefix}/analyses/{aid}/result").status_code == 403
    assert other.get(f"/analyses/{aid}/evidence/{eid}").status_code == 403
    with c.db.uow() as session:
        session.get(FactRecord, body["captureRef"]["factRecordId"]).revoked = True
    assert client.get(f"/api/v1/{prefix}/analyses/{aid}/result").status_code == 403


def test_partial_is_success_without_gateway_and_fixture_capture_dedup(seeded):
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture"}), seeded.db, seeded.store)
    q = query()
    bundle = fixture_bundle("CONTRIBUTION", q)
    bundle["current"]["orders"][0]["fulfillmentCost"] = None
    first = publish_capture(c, seeded.scope, "CONTRIBUTION", q, bundle, source_mode="fixture")
    second = publish_capture(c, seeded.scope, "CONTRIBUTION", q, bundle, source_mode="fixture")
    assert first["captureRef"] == second["captureRef"]
    client = client_for(c)
    response = client.post("/api/v1/finance/analyses", json={"captureRef": first["captureRef"], "questionKind": "FIN_REPORT", "question": ""}, headers={"Idempotency-Key": "partial"})
    aid = response.json()["analysisId"]
    asyncio.run(c.executor.execute())
    view = client.get(f"/api/v1/finance/analyses/{aid}/result").json()
    assert view["state"] == "SUCCEEDED" and view["assessment"]["quality"] == "PARTIAL"
    assert next(m["value"] for m in view["metrics"] if m["metricCode"] == "fin.known_contribution_before_ads") == "55.00"


def test_http_rejects_forged_fields_and_origin(seeded):
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture"}), seeded.db, seeded.store)
    client = client_for(c)
    assert client.post("/api/v1/finance/captures", json={**query(), "actorId": "DEMO_A"}).status_code == 400
    assert client.post("/api/v1/finance/captures", json=query(), headers={"Origin": "http://bad.invalid"}).status_code == 403
    bad = query()
    bad["window"]["from"] = "2026-11-10T01:00:00Z"
    assert client.post("/api/v1/finance/captures", json=bad).status_code == 400
    assert client.get("/workbench/finance").status_code == client.get("/workbench/advertising").status_code == 200


def test_capture_content_revisions_and_workspace_records(seeded):
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture"}), seeded.db, seeded.store)
    q = query()
    b = fixture_bundle("CONTRIBUTION", q)
    first = publish_capture(c, seeded.scope, "CONTRIBUTION", q, b, source_mode="fixture")
    b["current"]["orders"][0]["refundTotal"] = "20"
    second = publish_capture(c, seeded.scope, "CONTRIBUTION", q, b, source_mode="fixture")
    assert first["captureRef"] != second["captureRef"]
    client = client_for(c)
    aid = client.post("/api/v1/finance/analyses", json={"captureRef": second["captureRef"],
        "questionKind": "FIN_REPORT", "question": ""}, headers={"Idempotency-Key": "overview"}).json()["analysisId"]
    assert asyncio.run(c.executor.execute())
    item = next(x for x in client.get("/api/v1/workspace/overview").json()["items"] if x["id"] == aid)
    assert item["agent"] == "finance" and "利润贡献" in item["title"]
    assert "40.00" in client.get(f"/api/v1/finance/analyses/{aid}/result").text


def test_missing_model_report_works_and_diagnostic_release_is_explicit(seeded):
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture", "provider_mode": "real-model",
        "model_api_key": SecretStr(""), "model_base_url": "", "model_id": "", "performance_diagnostics_enabled": False}), seeded.db, seeded.store)
    client = client_for(c)
    q = query()
    q["comparisonWindow"] = {"from": "2026-11-09T00:00:00Z", "to": "2026-11-10T00:00:00Z"}
    ref = client.post("/api/v1/finance/captures", json=q).json()["captureRef"]
    aid = client.post("/api/v1/finance/analyses", json={"captureRef": ref, "questionKind": "FIN_REPORT", "question": ""},
        headers={"Idempotency-Key": "no-model"}).json()["analysisId"]
    assert asyncio.run(c.executor.execute())
    v = client.get(f"/api/v1/finance/analyses/{aid}/result").json()
    assert v["state"] == "SUCCEEDED" and v["usageSummary"]["realProviderSends"] == 0
    blocked = client.post("/api/v1/finance/analyses", json={"captureRef": ref,
        "questionKind": "CONTRIBUTION_DIAGNOSIS", "question": "核查费用变化"}, headers={"Idempotency-Key": "release"})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "DIAGNOSTIC_NOT_RELEASED"


def test_concurrent_identical_capture_is_deduplicated(seeded):
    from concurrent.futures import ThreadPoolExecutor
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture"}), seeded.db, seeded.store)
    q = query()
    b = fixture_bundle("CONTRIBUTION", q)
    def publish(_):
        return publish_capture(c, seeded.scope, "CONTRIBUTION", q, b, source_mode="fixture")["captureRef"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        refs = list(pool.map(publish, range(2)))
    assert refs[0] == refs[1]


def test_advertising_uses_only_declared_attribution_and_campaign_options(seeded):
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture"}), seeded.db, seeded.store)
    client = client_for(c)
    q = query(False)
    assert client.post("/api/v1/advertising/captures", json={**q,"attributionWindowDays":14}).status_code == 400
    assert client.post("/api/v1/advertising/captures", json={**q,"campaignId":"foreign"}).status_code == 403
    assert client.post("/api/v1/advertising/captures", json={**q,"campaignId":"1"}).status_code == 200


def test_history_pagination_follows_created_at_then_id(seeded):
    from datetime import datetime, timedelta
    from commerce_hub.infrastructure.mysql import AnalysisRun
    c = Container(seeded.settings.model_copy(update={"performance_source_mode": "fixture"}), seeded.db, seeded.store)
    client = client_for(c)
    ref = client.post("/api/v1/finance/captures", json=query()).json()["captureRef"]
    ids = [client.post("/api/v1/finance/analyses", json={"captureRef":ref,"questionKind":"FIN_REPORT","question":""},
        headers={"Idempotency-Key":"history-"+str(i)}).json()["analysisId"] for i in range(3)]
    with c.db.uow() as session:
        for i, aid in enumerate(ids):
            session.get(AnalysisRun, aid).created_at = datetime(2026,11,1) + timedelta(days=2-i)
    collected, cursor = [], None
    for _ in range(3):
        params = {"limit":1}
        if cursor:
            params["cursor"] = cursor
        body = client.get("/api/v1/finance/analyses", params=params).json()
        collected.append(body["items"][0]["analysisId"])
        cursor = body["nextCursor"]
    assert collected == ids
