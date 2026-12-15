"""Bounded real cloud smoke using synthetic data only; not a heldout quality certificate."""

import asyncio
import json
import argparse
from decimal import Decimal
from sqlalchemy import select, delete
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.clock import new_id, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.mysql import (
    Base,
    Actor,
    AgentTask,
    FactRecord,
    AnalysisRun,
    KnowledgeDocument,
    ReplenishmentProposal,
    ReplenishmentExecution,
)
from commerce_hub.modules.integrations.seed import SeedImporter
from commerce_hub.entrypoints.api.routers.replenishment import request_for


SMOKE_DATABASE_TARGET = ("127.0.0.1", 13308, "commerce_hub_agents")


def prepare(c):
    url = c.db.engine.url
    if (url.host, url.port, url.database) != SMOKE_DATABASE_TARGET:
        raise HubError("CLOUD_SMOKE_DATABASE_DENIED", 403)
    c.db.migrate()
    with c.db.uow() as s:
        if set(s.scalars(select(Actor.id))) - {"DEMO_A", "DEMO_B", "APPROVER", "DEMO_APPROVER"}:
            raise HubError("NON_DEMO_ACTORS_PRESENT", 403)
        if any(st not in {"SYNTHETIC", "SYNTHETIC_RP"} for st in s.scalars(select(FactRecord.source_system))):
            raise HubError("NON_SYNTHETIC_FACTS_PRESENT", 403)
        if (
            any(st in {"PENDING", "RUNNING"} for st in s.scalars(select(AnalysisRun.state)))
            or any(st in {"READY", "RUNNING", "PENDING"} for st in s.scalars(select(AgentTask.state)))
            or any(
                st in {"PENDING_APPROVAL", "APPROVED", "EXECUTING"}
                for st in s.scalars(select(ReplenishmentProposal.state))
            )
            or any(st != "SUCCEEDED" for st in s.scalars(select(ReplenishmentExecution.state)))
        ):
            raise HubError("ACTIVE_WORK_PRESENT", 409)
        seed = json.loads((ROOT / "fixtures/demo/seed.json").read_text("utf8"))
        expected = {
            (
                d["tenantId"],
                d["environment"],
                d["documentId"],
                d["version"],
                d["contentHash"],
                d["metadataHash"],
            )
            for d in seed["documents"]
        }
        known_facts = {
            (
                f["tenantId"],
                f["environment"],
                f["storeId"],
                "SYNTHETIC",
                f["sourceId"],
                f["version"],
                f["contentHash"],
            )
            for f in seed["facts"]
        }
        rp = json.loads((ROOT / "fixtures/replenishment/skus.json").read_text("utf8"))
        known_facts.update(
            ("DEMO_TA", "sandbox", "SA", "SYNTHETIC_RP", f["sku"], digest(f), digest(f)) for f in rp["skus"]
        )
        for f in s.scalars(select(FactRecord)):
            if (
                f.tenant_id,
                f.environment,
                f.store_id,
                f.source_system,
                f.source_id,
                f.source_version,
                f.content_hash,
            ) not in known_facts:
                raise HubError("NON_SYNTHETIC_FACTS_PRESENT", 403)
        for d in s.scalars(select(KnowledgeDocument)):
            if (
                d.tenant_id,
                d.environment,
                d.document_id,
                d.version,
                d.content_hash,
                d.metadata_hash,
            ) not in expected:
                raise HubError("NON_SYNTHETIC_KNOWLEDGE_PRESENT", 403)
        for table in reversed(Base.metadata.sorted_tables):
            s.execute(delete(table))
    SeedImporter(c.db, c.store, c.settings).run(
        json.loads((ROOT / "fixtures/demo/seed.json").read_text("utf8"))
    )


def validate_profile(c):
    if (
        c.settings.provider_mode != "real-model"
        or c.settings.billing_currency != "CNY"
        or c.settings.source_mode != "fixture"
        or c.settings.replenishment_source_mode != "fixture"
        or c.settings.rp_erp_write_enabled
    ):
        raise HubError("REAL_SYNTHETIC_CNY_PROFILE_REQUIRED", 409)


async def drive_analysis(c, aid):
    with c.db.uow() as s:
        a = s.get(AnalysisRun, aid)
        from commerce_hub.infrastructure.mysql import AnalysisSnapshot

        snap = s.get(AnalysisSnapshot, a.snapshot_id)
        manifest = snap.manifest_json
        if manifest["sourceMode"] != "fixture" or any(
            f["sourceSystem"] not in {"SYNTHETIC", "SYNTHETIC_RP"} for f in manifest["facts"]
        ):
            raise HubError("REAL_SYNTHETIC_CNY_PROFILE_REQUIRED", 409)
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


async def main(prepare_demo=False, only=None):
    c = Container()
    validate_profile(c)
    if prepare_demo:
        prepare(c)
    if not c.gateway.verified():
        await c.gateway.preflight()
    token = c.auth.login("support-a", c.settings.demo_password_a.get_secret_value()).token
    scope = c.auth.resolve_scope(token)
    cx = json.loads((ROOT / "evals/mvp_cases.json").read_text("utf8"))["cases"][0]["request"]
    requests = [request_for(c, "SKU-A", "请解释当前补货建议和证据，保留数据来源与风险限制"), cx]
    report = {
        "runId": new_id(),
        "providerMode": "real-model",
        "sourceMode": "fixture",
        "orchestrator": "LangGraph",
        "requestedModel": c.settings.model_id,
        "currency": "CNY",
        "erpBusinessWrites": 0,
        "heldout": False,
        "cases": [],
    }
    for req in requests:
        if only and req["scenario"] != only:
            continue
        aid = c.analyses.create(scope, req, "cloud-" + new_id())["analysisId"]
        await drive_analysis(c, aid)
        view = c.analyses.result(scope, aid)
        model_requests = []
        with c.db.uow() as tx:
            runtime = tx.get(AnalysisRun, aid).runtime_json
            for call in runtime["callLedger"].values():
                for attempt in call["attempts"]:
                    if not attempt.get("responseRef"):
                        continue
                    wire = json.loads(c.store.read_named(attempt["responseRef"]))
                    model_requests.append(
                        {
                            k: wire.get(k)
                            for k in (
                                "providerRequestId",
                                "requestedModel",
                                "actualModel",
                                "currency",
                                "usage",
                                "knownCost",
                            )
                        }
                    )
        private = c.store.put_immutable(json.dumps(view, ensure_ascii=False).encode())
        report["cases"].append(
            {
                "modelRequests": model_requests,
                "scenario": req["scenario"],
                "analysisId": aid,
                "state": view["state"],
                "aiVerified": view["aiVerified"],
                "stopReason": view["stopReason"],
                "usageSummary": view["usageSummary"],
                "metrics": [{"code": m["metricCode"], "value": m["value"]} for m in view["metrics"]],
                "resultHash": private.content_hash,
            }
        )
    report["gate"] = (
        "REAL_CLOUD_SMOKE_PASS"
        if all(r["state"] == "SUCCEEDED" and r["aiVerified"] for r in report["cases"])
        else "REAL_CLOUD_SMOKE_INCOMPLETE"
    )
    report["knownCost"] = str(sum(Decimal(r["usageSummary"]["knownCost"]) for r in report["cases"]))
    output = ROOT / (
        "docs/delivery/unified-cloud-smoke-" + only.lower() + ".json"
        if only
        else "docs/delivery/unified-cloud-smoke.json"
    )
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["gate"] == "REAL_CLOUD_SMOKE_PASS" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-demo", action="store_true")
    parser.add_argument("--only", choices=["REPLENISHMENT", "CX_KNOWLEDGE"])
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.prepare_demo, args.only)))
