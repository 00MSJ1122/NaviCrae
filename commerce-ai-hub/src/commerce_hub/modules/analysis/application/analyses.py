import json
from sqlalchemy import select
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.bootstrap.releases import contracts
from commerce_hub.bootstrap.profiles import scenario_profile
from commerce_hub.foundation.clock import canonical, digest, new_id, iso
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, is_workspace_admin
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import Actor, AnalysisRun, AnalysisSnapshot, AgentTask, AuditEvent
from commerce_hub.modules.domain.scenarios.cx_knowledge.routing import route_and_validate
from commerce_hub.modules.analysis.runtime.runtime_store import TERMINAL


class AnalysisService:
    def __init__(self, db, store, settings, snapshots, reports, gateway):
        self.db, self.store, self.settings = db, store, settings
        self.snapshots, self.reports, self.gateway = snapshots, reports, gateway

    def create(self, scope, request, key):
        req = route_and_validate(request)
        domain_agent, prefix = scenario_profile(req["scenario"])
        if req["scenario"] not in self.settings.enabled_scenarios:
            raise HubError("SCENARIO_NOT_ENABLED", 409)
        if not key or len(key) > 128:
            raise HubError("IDEMPOTENCY_KEY_REQUIRED")
        performance = req["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}
        from commerce_hub.contracts.performance import execution_mode
        deterministic = performance and execution_mode(req) == "DETERMINISTIC"
        if performance and not deterministic and not self.settings.performance_diagnostics_enabled:
            raise HubError("DIAGNOSTIC_NOT_RELEASED", 409)
        if not performance and self.settings.provider_mode == "real-model" and (
            self.settings.model_status == "NOT_CONFIGURED" or not self.gateway.verified()
        ):
            raise HubError("MODEL_NOT_CONFIGURED", 409)
        wire = scope.to_wire()
        with self.db.uow() as s:
            request_hash = digest(req)
            key_hash = digest(key.encode())
            old = s.scalar(
                select(AnalysisRun).where(
                    AnalysisRun.tenant_id == scope.tenant_id,
                    AnalysisRun.environment == scope.environment,
                    AnalysisRun.actor_id == scope.actor_id,
                    AnalysisRun.key_hash == key_hash,
                )
            )
            if old:
                if old.request_hash != request_hash:
                    raise HubError("IDEMPOTENCY_KEY_REUSED", 409)
                self.authorize(s, scope, old.id)
                task = s.scalar(
                    select(AgentTask).where(AgentTask.analysis_id == old.id, AgentTask.task_type == "DOMAIN")
                )
                raise HubError("ANALYSIS_ALREADY_EXISTS", 409, existingAnalysisId=old.id, taskId=task.id)
            ref = self.snapshots.freeze(req, wire, self.settings.release_id, s)
            aid = new_id()
            did = new_id()
            rid = new_id()
            runtime = json.loads((ROOT / "assets/contracts/initial-runtime.json").read_text(encoding="utf-8"))
            runtime["budget"]["costCap"] = str(
                self.settings.analysis_cost_cap
                if self.settings.billing_currency == "CNY"
                else self.settings.analysis_cost_cap_usd
            )
            runtime["budget"]["currency"] = self.settings.billing_currency
            if performance:
                runtime["runtimeVersion"], runtime["contractVersion"] = "2.4", "2.1-finads-draft"
                runtime["budget"]["reservedRequiredSuffix"] = 0 if deterministic else 1
                nodes = [{"nodeKey": prefix + "-domain", "agentId": domain_agent, "taskType": "DOMAIN",
                          "mode": "DIRECT", "dependsOn": [], "required": True}]
                if not deterministic:
                    nodes.append({"nodeKey": prefix + "-review", "agentId": "A08", "taskType": "REVIEW",
                                  "mode": "DIRECT", "dependsOn": [prefix + "-domain"], "required": True})
                runtime["plan"].update(primaryScenario=req["scenario"], nodes=nodes, summary="固定只读阶段与显式解释模式")
            contracts().validate(None, runtime, "cx-runtime")
            row = AnalysisRun(
                id=aid,
                actor_id=scope.actor_id,
                tenant_id=scope.tenant_id,
                environment=scope.environment,
                scope_hash=wire["scopeHash"],
                auth_epoch=scope.auth_epoch,
                request_hash=request_hash,
                key_hash=key_hash,
                snapshot_id=ref["snapshotId"],
                capability_release_id=self.settings.release_id,
                provider_mode=self.settings.provider_mode,
                state="PENDING",
                runtime_json=runtime,
            )
            s.add(row)
            s.flush()
            tasks = [
                (did, prefix + "-domain", domain_agent, "DOMAIN", "READY"),
                (rid, prefix + "-review", "A08", "REVIEW", "PENDING"),
            ]
            if deterministic:
                tasks = tasks[:1]
            for tid, node, agent, kind, state in tasks:
                body = {
                    "requestHash": request_hash,
                    "snapshotRef": ref,
                    "agentId": agent,
                    "release": self.settings.release_id,
                }
                artifact = self.store.put_immutable(canonical(body).encode())
                cp = {
                    "mode": "DIRECT",
                    "taskInputHash": artifact.content_hash,
                    "phase": "OBSERVE",
                    "roundReserved": 0,
                    "activeRound": None,
                    "operationKey": node,
                    "callOrdinal": 0,
                    "completedCallIds": [],
                    "schemaRepairUsed": False,
                }
                task = AgentTask(
                    id=tid,
                    analysis_id=aid,
                    plan_version=1,
                    node_key=node,
                    agent_id=agent,
                    task_type=kind,
                    mode="DIRECT",
                    state=state,
                    attempt=1,
                    input_ref=artifact.path,
                    input_hash=artifact.content_hash,
                    checkpoint=cp,
                )
                s.add(task)
            s.add(
                AuditEvent(
                    id=new_id(),
                    actor_id=scope.actor_id,
                    analysis_id=aid,
                    event_type="ANALYSIS_CREATED",
                    reason_code="FIXED_CX_PLAN",
                    details_json={
                        "providerMode": self.settings.provider_mode,
                        "sourceMode": self.settings.source_mode,
                    },
                )
            )
        return {"analysisId": aid, "taskId": did, "state": "PENDING"}

    def authorize(self, s, scope, analysis_id):
        CurrentAccess(self.db).check(scope.to_wire(), s)
        row = s.get(AnalysisRun, analysis_id)
        if not row:
            raise HubError("ANALYSIS_NOT_FOUND", 404)
        if (
            row.actor_id != scope.actor_id and not is_workspace_admin(s.get(Actor, scope.actor_id))
            or row.tenant_id != scope.tenant_id
            or row.environment != scope.environment
        ):
            raise HubError("ANALYSIS_ACCESS_DENIED", 403)
        snap = s.get(AnalysisSnapshot, row.snapshot_id)
        manifest = self.snapshots.read(
            {"snapshotId": snap.id, "manifestHash": snap.manifest_hash}, snap.manifest_json["scope"], s
        )
        if not set(manifest["scope"]["storeIds"]) <= set(scope.store_ids):
            raise HubError("ANALYSIS_ACCESS_DENIED", 403)
        if row.provider_mode != self.settings.provider_mode or manifest[
            "sourceMode"
        ] != self.settings.source_mode_for(manifest["request"]["scenario"]):
            raise HubError("ANALYSIS_MODE_MISMATCH", 409)
        try:
            self.settings.check_release(row.provider_mode, row.capability_release_id)
        except ValueError:
            raise HubError("RELEASE_MISMATCH", 409) from None
        return row, manifest

    def status(self, scope, analysis_id):
        with self.db.uow() as s:
            row, m = self.authorize(s, scope, analysis_id)
            return {
                "scenario": m["request"]["scenario"],
                "analysisId": row.id,
                "state": row.state,
                "stopReason": row.stop_reason,
                "providerMode": row.provider_mode,
                "sourceMode": m["sourceMode"],
                "startedAt": iso(row.started_at) if row.started_at else None,
                "deadlineAt": iso(row.deadline_at) if row.deadline_at else None,
                "tasks": self.reports.trace(s, row.id, row.provider_mode),
                "usageSummary": self.reports.usage(row.runtime_json, row.provider_mode),
            }

    def result(self, scope, analysis_id):
        with self.db.uow() as s:
            row, m = self.authorize(s, scope, analysis_id)
            if row.state not in TERMINAL:
                raise HubError("RESULT_NOT_READY", 409)
            domain = None
            if row.state != "FAILED":
                _, domain = self.reports.load_domain(s, row.id)
                self.reports.evidence.guard_for_analysis(s, row.id, m, domain)
            if row.result_ref:
                view = json.loads(self.store.read(ArtifactRef(row.result_ref, row.result_hash)))
            else:
                view = self.reports.build_view(s, row, m, domain)
            if m["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"} and row.result_ref:
                return view
            view["traceSummary"] = self.reports.trace(s, row.id, row.provider_mode)
            view["usageSummary"] = self.reports.usage(row.runtime_json, row.provider_mode)
            return view
