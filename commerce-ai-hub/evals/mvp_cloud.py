"""Two de-identified synthetic inputs through existing real-model gateway and A08."""
import asyncio
import json
from commerce_hub.bootstrap.container import Container
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.entrypoints.api.routers.finance import FinanceCommand
from commerce_hub.entrypoints.api.routers.advertising import AdvertisingCommand
from commerce_hub.foundation.clock import new_id, iso, utcnow
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.mysql import Actor, AnalysisRun
from commerce_hub.modules.integrations.performance_fixture import fixture_bundle
from commerce_hub.modules.integrations.performance_sources import publish_capture, analysis_request
from .mvp_common import drain

async def main():
    c = Container(Settings().model_copy(update={"performance_source_mode": "fixture", "performance_diagnostics_enabled": True, "rp_erp_write_enabled": False,
        "business_forms_erp_write_enabled": False}))
    if c.settings.provider_mode != "real-model":
        raise RuntimeError("REAL_MODEL_PROFILE_REQUIRED")
    if not c.gateway.verified():
        await c.gateway.preflight()
    with c.db.uow() as s:
        a = s.get(Actor, "DEMO_A")
        scope = AuthorizedScope(a.id, a.tenant_id, a.environment, tuple(a.store_ids), a.auth_epoch)
    cases = []
    for scenario, typ, kind, extra in [("CONTRIBUTION", FinanceCommand, "CONTRIBUTION_DIAGNOSIS", {"includeAdvertising": False}),
        ("ADS_OPERATIONS", AdvertisingCommand, "FUNNEL_CHANGE", {"campaignId": None, "attributionWindowDays": 7})]:
        q = {"storeId": scope.store_ids[0], "window": {"from": "2026-11-10T00:00:00Z", "to": "2026-11-11T00:00:00Z"},
            "comparisonWindow": {"from": "2026-11-09T00:00:00Z", "to": "2026-11-10T00:00:00Z"},
            "asOf": "2026-11-20T00:00:00Z", "currency": "USD", "businessTimezone": "UTC", **extra}
        bundle = fixture_bundle(scenario, q)
        if scenario == "CONTRIBUTION":
            bundle["baseline"]["orders"][0]["refundTotal"] = "0"
        got = publish_capture(c, scope, scenario, q, bundle, source_mode="fixture")
        cmd = typ(captureRef=got["captureRef"], questionKind=kind, question="解释程序已经确认的变化与限制，提出可验证的核查顺序。")
        aid = c.analyses.create(scope, analysis_request(c, scope, scenario, cmd), "mvp-cloud-"+new_id())["analysisId"]
        await drain(c, aid)
        view = c.analyses.result(scope, aid)
        with c.db.uow() as s:
            rt = s.get(AnalysisRun, aid).runtime_json
            calls = [{"operationKey": x["operationKey"], "status": x["status"],
                "attemptCount": len(x["attempts"]), "responseRefs": [a["responseRef"] for a in x["attempts"]]} for x in rt["callLedger"].values()]
        cases.append({"scenario": scenario, "analysisId": aid, "state": view["state"], "aiVerified": view["aiVerified"],
            "stopReason": view["stopReason"], "usageSummary": view["usageSummary"], "calls": calls})
    report = {"runAt": iso(utcnow()), "sourceMode": "fixture", "datasetKind": "SYNTHETIC", "providerMode": "real-model",
        "heldout": False, "businessSignoff": False, "erpBusinessWrites": 0, "cases": cases,
        "passed": all(x["aiVerified"] for x in cases)}
    (ROOT / "docs/delivery/mvp-cloud-smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report["passed"] else 1

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
