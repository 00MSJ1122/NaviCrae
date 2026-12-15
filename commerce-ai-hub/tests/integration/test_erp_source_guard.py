import asyncio
import copy
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.source_access import SourceAccessGuard
from commerce_hub.modules.integrations.adapters.teaching_erp.pull import collect, publish
from tests.integration.test_erp_capture import FakeSource
from tests.integration.test_erp_mapping import profile


def setup_erp(x):
    data = asyncio.run(collect(FakeSource(), profile(), x.scope.to_wire(), "ORD-1"))
    ref = publish(x.db, x.store, x.scope, data)
    from commerce_hub.foundation.clock import iso, parse_time
    from datetime import timedelta

    request = copy.deepcopy(x.cases[3]["request"])
    request["asOf"] = data["captureCompletedAt"]
    request["window"] = {
        "from": iso(parse_time(data["captureCompletedAt"]) - timedelta(days=1)),
        "to": data["captureCompletedAt"],
    }
    request["parameters"]["subjectOrderId"] = ref["sourceId"]
    c = Container(
        settings=x.settings.model_copy(update={"source_mode": "erp-readonly"}), db=x.db, store=x.store
    )
    return c, request, data


def test_source_guard_rechecks_order_and_rejects_changed_or_revoked(seeded):
    c, request, data = setup_erp(seeded)
    out = c.analyses.create(seeded.scope, request, "erp-guard")

    async def checker(p, wire, order_sn):
        return await collect(FakeSource(), p, wire, order_sn)

    guard = SourceAccessGuard(
        c.db, c.store, c.settings, c.analyses, profile_loader=lambda: profile(), collector=checker
    )
    asyncio.run(guard.check(seeded.scope, out["analysisId"]))

    async def changed(*args):
        return {**data, "erpProjectionHash": "changed"}

    guard.collector = changed
    with pytest.raises(HubError, match="SOURCE_CHANGED"):
        asyncio.run(guard.check(seeded.scope, out["analysisId"]))

    async def denied(*args):
        raise HubError("ERP_SOURCE_DENIED", 403)

    guard.collector = denied
    with pytest.raises(HubError, match="ERP_SOURCE_DENIED"):
        asyncio.run(guard.check(seeded.scope, out["analysisId"]))
    guard.collector = checker
    guard.profile_loader = lambda: {**profile(), "mappingVersion": "v2"}
    with pytest.raises(HubError, match="ERP_MAPPING_CHANGED"):
        asyncio.run(guard.check(seeded.scope, out["analysisId"]))


def test_erp_missing_facts_blocks_without_fixture_policy_or_model(seeded):
    c, request, data = setup_erp(seeded)
    c.origin.collector = lambda *args: collect(FakeSource(), profile(), seeded.scope.to_wire(), "ORD-1")
    c.origin.profile_loader = lambda: profile()
    out = c.analyses.create(seeded.scope, request, "erp-missing")
    asyncio.run(c.executor.execute(out["taskId"]))
    result = c.analyses.result(seeded.scope, out["analysisId"])
    assert result["state"] == "BLOCKED" and result["answer"] is None
    assert result["sourceMode"] == "erp-readonly" and result["usageSummary"]["logicalCalls"] == 0
    assert result["evidenceRefs"]


def test_api_source_denial_overrides_etag_and_preserves_history(seeded):
    from tests.integration.test_api_reports import client_for
    from commerce_hub.infrastructure.mysql import AnalysisRun

    c, request, data = setup_erp(seeded)
    c.origin.collector = lambda *args: collect(FakeSource(), profile(), seeded.scope.to_wire(), "ORD-1")
    c.origin.profile_loader = lambda: profile()
    out = c.analyses.create(seeded.scope, request, "erp-api-guard")
    asyncio.run(c.executor.execute(out["taskId"]))
    client = client_for(c)
    aid = out["analysisId"]
    result = client.get("/analyses/" + aid + "/result")
    assert result.status_code == 200
    eid = result.json()["evidenceRefs"][0]["evidenceId"]

    async def denied(*args):
        raise HubError("ERP_SOURCE_DENIED", 403)

    c.origin.collector = denied
    for url in ["/analyses/" + aid + "/result", "/analyses/" + aid + "/evidence/" + eid]:
        r = client.get(url, headers={"If-None-Match": result.headers["etag"]})
        assert r.status_code == 403 and set(r.json()) == {"error"}
    with c.db.uow() as s:
        assert s.get(AnalysisRun, aid).state == "BLOCKED"
