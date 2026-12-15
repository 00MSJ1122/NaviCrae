"""Bounded real DeepSeek acceptance against de-identified synthetic operations facts, never resets DB."""

import argparse
import asyncio
import json
from sqlalchemy import select
from commerce_hub.bootstrap.container import Container
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.clock import new_id
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.mysql import Actor, AgentTask, AnalysisRun
from commerce_hub.modules.integrations.operations import publish_operations
from commerce_hub.entrypoints.api.routers.operations import AnalysisBody, request_for_operations


async def main(scenarios=("SUPPLY_OPERATIONS", "SERVICE_OPERATIONS")):
    settings = Settings().model_copy(update={"operations_source_mode": "fixture"})
    if (
        settings.provider_mode != "real-model"
        or settings.billing_currency != "CNY"
        or settings.rp_erp_write_enabled
    ):
        raise RuntimeError("REAL_CNY_READONLY_PROFILE_REQUIRED")
    c = Container(settings)
    if not c.gateway.verified():
        await c.gateway.preflight()
    with c.db.uow() as s:
        a = s.get(Actor, "DEMO_A")
        assert a.enabled
        scope = AuthorizedScope(a.id, a.tenant_id, a.environment, tuple(a.store_ids), a.auth_epoch)
    publish_operations(c, scope, json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8")))
    cases = []
    for scenario in scenarios:
        req = request_for_operations(
            c,
            scope,
            AnalysisBody(
                scenario=scenario,
                storeId="SA",
                question="解释已登记的业务异常、核查证据、数据限制和内部协调建议",
            ),
        )
        aid = c.analyses.create(scope, req, "operations-cloud-" + new_id())["analysisId"]
        for _ in range(8):
            with c.db.uow() as s:
                ids = list(
                    s.scalars(
                        select(AgentTask.id).where(AgentTask.analysis_id == aid, AgentTask.state == "READY")
                    )
                )
            if not ids:
                break
            for tid in ids:
                await c.executor.execute(tid)
        view = c.analyses.result(scope, aid)
        calls = []
        with c.db.uow() as s:
            for call in s.get(AnalysisRun, aid).runtime_json["callLedger"].values():
                for attempt in call["attempts"]:
                    if attempt.get("responseRef"):
                        wire = json.loads(c.store.read_named(attempt["responseRef"]))
                        calls.append(
                            {
                                k: wire.get(k)
                                for k in (
                                    "providerRequestId",
                                    "requestedModel",
                                    "actualModel",
                                    "usage",
                                    "knownCost",
                                    "currency",
                                )
                            }
                        )
        cases.append(
            {
                "scenario": scenario,
                "analysisId": aid,
                "state": view["state"],
                "aiVerified": view["aiVerified"],
                "stopReason": view["stopReason"],
                "usageSummary": view["usageSummary"],
                "modelRequests": calls,
            }
        )
    report = {
        "runId": new_id(),
        "sourceMode": "fixture",
        "datasetKind": "SYNTHETIC_FIXTURE",
        "providerMode": "real-model",
        "orchestrator": "LangGraph",
        "erpBusinessWrites": 0,
        "heldout": False,
        "cases": cases,
        "gate": "REAL_OPERATIONS_CLOUD_PASS"
        if all(x["state"] == "SUCCEEDED" and x["aiVerified"] for x in cases)
        else "REAL_OPERATIONS_CLOUD_INCOMPLETE",
    }
    filename = (
        "operations-cloud-smoke.json"
        if len(scenarios) == 2
        else "operations-cloud-" + scenarios[0].lower() + ".json"
    )
    path = ROOT / "docs/delivery" / filename
    if path.exists():
        path.rename(path.with_name("operations-cloud-smoke-previous-" + new_id() + ".json"))
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report["gate"] == "REAL_OPERATIONS_CLOUD_PASS" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=["SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"])
    args = parser.parse_args()
    raise SystemExit(
        asyncio.run(main((args.scenario,) if args.scenario else ("SUPPLY_OPERATIONS", "SERVICE_OPERATIONS")))
    )
