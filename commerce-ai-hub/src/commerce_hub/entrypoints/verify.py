import asyncio
import json
import time
from decimal import Decimal
from pathlib import Path
import httpx
from sqlalchemy import select
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.foundation.clock import canonical, digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AgentTask


async def run_cases(c, path, mode):
    if mode != c.settings.provider_mode or c.settings.source_mode != "fixture":
        raise HubError("EVALUATION_PROFILE_MISMATCH", 409)
    if mode == "real-model" and not c.gateway.verified():
        raise HubError("MODEL_PREFLIGHT_REQUIRED", 409)
    raw = Path(path).read_bytes()
    data = json.loads(raw)
    if data.get("heldout") is not False or len(data.get("cases", [])) != 12:
        raise HubError("MVP_PUBLIC_CASE_SET_REQUIRED")
    run_id = new_id()
    records = []
    ready = 0
    app = create_app(container=c)
    actors = {
        "DEMO_A": (c.settings.demo_username_a, c.settings.demo_password_a.get_secret_value()),
        "DEMO_B": ("support-b", c.settings.demo_password_b.get_secret_value()),
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=c.settings.allowed_origin
    ) as client:
        actor = None
        csrf = ""
        for case in data["cases"]:
            if case["actorId"] not in actors:
                raise HubError("UNKNOWN_EVAL_ACTOR")
            if actor != case["actorId"]:
                name, password = actors[case["actorId"]]
                reply = await client.post(
                    "/auth/login",
                    json={"username": name, "password": password},
                    headers={"Origin": c.settings.allowed_origin},
                )
                if reply.status_code != 200:
                    raise HubError("DEMO_LOGIN_NOT_CONFIGURED", 409)
                csrf = reply.json()["csrfToken"]
                actor = case["actorId"]
            headers = {
                "Origin": c.settings.allowed_origin,
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "verify:" + run_id + ":" + case["caseId"],
            }
            started = time.monotonic()
            response = await client.post("/analyses", json=case["request"], headers=headers)
            expected = case["expected"]
            errors = []
            record = {
                "caseId": case["caseId"],
                "intent": case["request"]["parameters"]["intent"],
                "httpCreate": response.status_code,
                "analysisId": None,
                "aiVerified": False,
                "realProviderSends": 0,
                "ready": expected["dataStatus"] == "READY",
            }
            if response.status_code != expected["httpCreate"]:
                errors.append("HTTP_CREATE_MISMATCH")
            if response.status_code == 202:
                aid = response.json()["analysisId"]
                record["analysisId"] = aid
                until = time.monotonic() + 125
                while time.monotonic() < until:
                    status = await client.get("/analyses/" + aid)
                    if status.status_code != 200:
                        errors.append("STATUS_READ_FAILED")
                        break
                    if status.json()["state"] in {"SUCCEEDED", "BLOCKED", "DEGRADED", "FAILED"}:
                        break
                    with c.db.uow() as s:
                        task_ids = list(
                            s.scalars(
                                select(AgentTask.id)
                                .where(AgentTask.analysis_id == aid)
                                .order_by(AgentTask.node_key)
                            )
                        )
                    for task_id in task_ids:
                        await c.executor.execute(task_id)
                    await asyncio.sleep(0.01)
                result = await client.get("/analyses/" + aid + "/result")
                if result.status_code != 200:
                    errors.append("RESULT_READ_FAILED")
                else:
                    view = result.json()
                    actual_disposition = (view.get("assessment") or {}).get("answerDisposition")
                    record.update(
                        {
                            "state": view["state"],
                            "disposition": actual_disposition,
                            "aiVerified": view["aiVerified"],
                            "realProviderSends": view["usageSummary"]["realProviderSends"],
                            "snapshotId": view["snapshotId"],
                            "stopReason": view["stopReason"],
                        }
                    )
                    is_ready = expected["dataStatus"] == "READY"
                    if is_ready:
                        ready += 1
                        want = "DEGRADED" if mode == "replay" else "SUCCEEDED"
                        if view["state"] != want or view["aiVerified"] != (mode == "real-model"):
                            errors.append("READY_MODE_OR_STATE_MISMATCH")
                    elif view["state"] != expected["analysisState"]:
                        errors.append("REQUIRED_GAP_STATE_MISMATCH")
                    if actual_disposition != expected["disposition"]:
                        errors.append("DISPOSITION_MISMATCH")
                    if "ageDays" in expected:
                        metric = next(
                            (m for m in view["metrics"] if m["metricCode"] == "CX_RETURN_AGE_DAYS"), None
                        )
                        if not metric or Decimal(str(metric["value"])) != Decimal(expected["ageDays"]):
                            errors.append("CALENDAR_BOUNDARY_MISMATCH")
                    if mode == "replay" and (
                        view["answer"] is not None
                        or view["aiVerified"]
                        or view["usageSummary"]["realProviderSends"]
                    ):
                        errors.append("REPLAY_MISREPRESENTED_AS_REAL")
            record["durationSeconds"] = round(time.monotonic() - started, 3)
            if record["analysisId"]:
                with c.db.uow() as s:
                    from commerce_hub.infrastructure.mysql import AnalysisRun

                    a = s.get(AnalysisRun, record["analysisId"])
                    record["usage"] = c.reports.usage(a.runtime_json, mode)
                    record["candidateDigest"] = a.runtime_json["review"]["candidateDigest"]
            record["passed"] = not errors
            record["errors"] = errors
            records.append(record)
    count = sum(r["passed"] for r in records)
    report = {
        "runId": run_id,
        "createdAt": iso(utcnow()),
        "profile": "cx_mvp",
        "providerMode": mode,
        "sourceMode": "fixture",
        "capabilityReleaseId": c.settings.release_id,
        "caseFileSha256": digest(raw),
        "heldout": False,
        "total": len(records),
        "readyCases": ready,
        "passed": count,
        "realProviderSends": sum(r["realProviderSends"] for r in records),
        "gate": "LOCAL_REPLAY_PASS"
        if count == 12 and mode == "replay"
        else "HUMAN_REVIEW_REQUIRED"
        if count == 12
        else "FAIL",
        "formalCxGate": "BLOCKED_MISSING_CX_HELDOUT",
        "cases": records,
    }
    saved = c.store.put_named("evaluations/" + run_id + "/report.json", canonical(report).encode())
    return {**report, "artifactRef": saved.path, "artifactHash": saved.content_hash}
