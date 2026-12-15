"""Read-only connection probe. Records missing business proof instead of inventing data."""
import asyncio
import json
from datetime import timedelta, datetime, timezone, time
from zoneinfo import ZoneInfo
from sqlalchemy import select
from commerce_hub.bootstrap.container import Container
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.clock import iso, utcnow, new_id
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.mysql import Actor, AgentTask
from commerce_hub.modules.integrations.adapters.data_platform.erp import capture
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile
from commerce_hub.modules.integrations.performance_sources import analysis_request
from commerce_hub.entrypoints.api.routers.finance import FinanceCommand
from commerce_hub.entrypoints.api.routers.advertising import AdvertisingCommand

async def main():
    c = Container(Settings().model_copy(update={"performance_source_mode": "erp-readonly", "rp_erp_write_enabled": False,
        "business_forms_erp_write_enabled": False}))
    p = load_operations_profile()
    with c.db.uow() as s:
        a = s.get(Actor, p["actorId"])
        scope = AuthorizedScope(a.id, a.tenant_id, a.environment, tuple(a.store_ids), a.auth_epoch)
    zone = ZoneInfo(p["businessTimezone"])
    end = utcnow().replace(tzinfo=timezone.utc).astimezone(zone).date() - timedelta(days=1)
    def stamp(day):
        return datetime.combine(day, time.min, zone).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    q = {"storeId": p["stores"][0]["localStoreId"], "window": {"from": stamp(end-timedelta(days=7)), "to": stamp(end)},
        "comparisonWindow": None, "asOf": iso(utcnow()), "currency": "USD", "businessTimezone": p["businessTimezone"]}
    cases = []
    for scenario, typ, kind, extra in [("CONTRIBUTION", FinanceCommand, "FIN_REPORT", {"includeAdvertising": False}),
        ("ADS_OPERATIONS", AdvertisingCommand, "ADS_FUNNEL_REPORT", {"campaignId": None, "attributionWindowDays": 7})]:
        got = await capture(c, scope, scenario, {**q, **extra})
        command = typ(captureRef=got["captureRef"], questionKind=kind, question="")
        aid = c.analyses.create(scope, analysis_request(c, scope, scenario, command), "source-probe-"+new_id())["analysisId"]
        with c.db.uow() as s:
            ids = list(s.scalars(select(AgentTask.id).where(AgentTask.analysis_id == aid, AgentTask.state == "READY")))
        for tid in ids:
            await c.executor.execute(tid)
        view = c.analyses.result(scope, aid)
        cases.append({"scenario": scenario, "capture": got, "analysisId": aid, "state": view["state"],
            "quality": (view["assessment"] or {}).get("quality"), "gaps": view["requiredGaps"], "usageSummary": view["usageSummary"]})
    report = {"runAt": iso(utcnow()), "connectionId": p["connectionId"], "erpBusinessWrites": 0,
        "connectionVerified": True, "businessDataReady": all(x["quality"] == "COMPLETE" for x in cases), "cases": cases}
    path = ROOT / "docs/delivery/mvp-source-verification.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(report, ensure_ascii=True))

if __name__ == "__main__":
    asyncio.run(main())
