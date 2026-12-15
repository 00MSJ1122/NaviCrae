import asyncio
import json
import secrets
from commerce_hub.contracts.analysis import TaskLease
from datetime import timedelta
from sqlalchemy import select, or_, and_, cast, Numeric
from commerce_hub.bootstrap.releases import contracts, validate_contract
from commerce_hub.foundation.clock import canonical, digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AgentTask, AnalysisRun, AuditEvent, AnalysisSnapshot
from commerce_hub.modules.analysis.runtime.runtime_store import RuntimeStore, TERMINAL


class TaskExecutor:
    def __init__(
        self,
        db,
        store,
        settings,
        domain_handler=None,
        review_handler=None,
        source_guard=None,
        result_builder=None,
        review_finalizer=None,
        stop_fallback=None,
    ):
        self.db, self.store, self.settings = db, store, settings
        self.runtime = RuntimeStore(db, settings)
        self.domain_handler, self.review_handler = domain_handler, review_handler
        self.source_guard = source_guard
        self.result_builder, self.review_finalizer, self.stop_fallback = (
            result_builder,
            review_finalizer,
            stop_fallback,
        )

    def _stop(self, s, a, reason, state="FAILED"):
        from commerce_hub.modules.analysis.runtime.call_ledger import CallLedger

        snapshot = s.get(AnalysisSnapshot, a.snapshot_id)
        CallLedger(self.db, self.store, self.settings).settle_stopped(s, a, snapshot.manifest_json)
        fallback = self.stop_fallback(s, a, reason) if self.stop_fallback else None
        if fallback is not None:
            state = fallback["state"]
        a.state = state
        a.stop_reason = fallback["stopReason"] if fallback is not None else reason
        a.row_version += 1
        for t in s.scalars(
            select(AgentTask).where(AgentTask.analysis_id == a.id).order_by(AgentTask.id).with_for_update()
        ):
            if t.state in {"PENDING", "READY", "RUNNING"}:
                t.state = "FAILED" if t.state == "RUNNING" else "SKIPPED"
                t.lease_token = None
                t.lease_until = None
        if fallback is not None:
            artifact = self.store.put_immutable(canonical(fallback).encode())
            a.result_ref, a.result_hash = artifact.path, artifact.content_hash
        s.add(
            AuditEvent(
                id=new_id(),
                actor_id=a.actor_id,
                analysis_id=a.id,
                event_type="ANALYSIS_STOP",
                reason_code=reason,
                details_json={},
            )
        )

    def claim_ready_task(self, task_id=None):
        self.reconcile_stopped()
        now = utcnow()
        with self.db.uow() as s:
            q = (
                select(AgentTask.id)
                .join(AnalysisRun, AgentTask.analysis_id == AnalysisRun.id)
                .where(
                    AnalysisRun.state.in_(["PENDING", "RUNNING"]),
                    AgentTask.available_at <= now,
                    or_(
                        AgentTask.state == "READY",
                        and_(AgentTask.state == "RUNNING", AgentTask.lease_until <= now),
                    ),
                )
                .order_by(AgentTask.created_at, AgentTask.id)
            )
            if task_id:
                q = q.where(AgentTask.id == task_id)
            candidates = list(s.scalars(q.limit(10)))
        for tid in candidates:
            with self.db.uow() as s:
                try:
                    a, t, m = self.runtime.rows(s, tid)
                except HubError as error:
                    if error.status != 403:
                        raise
                    a, t, m = self.runtime.rows(s, tid, allow_revoked=True)
                    self._stop(s, a, "ACCESS_REVOKED")
                    continue
                now = utcnow()
                if (
                    a.state in TERMINAL
                    or t.state not in {"READY", "RUNNING"}
                    or (t.state == "RUNNING" and t.lease_until > now)
                ):
                    continue
                try:
                    self.settings.check_release(a.provider_mode, a.capability_release_id)
                except ValueError:
                    self._stop(s, a, "RELEASE_MISMATCH")
                    continue
                if not contracts().supports(t.agent_id, m["request"]["scenario"], t.mode, t.task_type):
                    self._stop(s, a, "ROLE_NOT_ENABLED")
                    continue
                if a.deadline_at and a.deadline_at <= now:
                    self._stop(s, a, "DEADLINE_EXCEEDED")
                    continue
                if t.state == "RUNNING" and t.attempt >= 2:
                    self._stop(s, a, "TASK_ATTEMPT_LIMIT")
                    continue
                if not a.started_at:
                    a.started_at = now
                    a.deadline_at = now + timedelta(seconds=120)
                if t.state == "RUNNING":
                    t.attempt += 1
                else:
                    t.attempt = max(1, t.attempt)
                a.state = "RUNNING"
                a.row_version += 1
                t.state = "RUNNING"
                t.lease_token = secrets.token_urlsafe(24)
                t.lease_until = min(now + timedelta(seconds=30), a.deadline_at)
                snapref = {"snapshotId": a.snapshot_id, "manifestHash": digest(m)}
                task_input = {
                    "requestHash": a.request_hash,
                    "snapshotRef": snapref,
                    "agentId": t.agent_id,
                    "release": a.capability_release_id,
                }
                if not t.input_ref:
                    artifact = self.store.put_immutable(canonical(task_input).encode())
                    t.input_ref, t.input_hash = artifact.path, artifact.content_hash
                    t.checkpoint = {
                        "mode": "DIRECT",
                        "taskInputHash": t.input_hash,
                        "phase": "OBSERVE",
                        "roundReserved": 0,
                        "activeRound": None,
                        "operationKey": t.node_key,
                        "callOrdinal": 0,
                        "completedCallIds": [],
                        "schemaRepairUsed": False,
                    }
                binding = {
                    "analysisId": a.id,
                    "taskId": t.id,
                    "planVersion": t.plan_version,
                    "attempt": t.attempt,
                    "leaseToken": t.lease_token,
                    "scope": m["scope"],
                    "capabilityReleaseId": a.capability_release_id,
                    "deadlineAt": iso(a.deadline_at),
                    "budgetId": a.id,
                    "bindingPhase": "ANALYSIS",
                    "agentId": t.agent_id,
                    "snapshotRef": snapref,
                }
                validate_contract("TaskBinding", binding)
                return TaskLease(binding, t.agent_id, t.task_type)
        return None

    def reconcile_stopped(self):
        from commerce_hub.modules.analysis.runtime.call_ledger import CallLedger

        with self.db.uow() as s:
            ids = list(
                s.scalars(
                    select(AnalysisRun.id)
                    .where(
                        AnalysisRun.state.in_(TERMINAL),
                        or_(
                            cast(
                                AnalysisRun.runtime_json["budget"]["reservedWorstCost"].as_string(),
                                Numeric(18, 6),
                            )
                            > 0,
                            cast(
                                AnalysisRun.runtime_json["budget"]["uncertainHold"].as_string(),
                                Numeric(18, 6),
                            )
                            > 0,
                        ),
                    )
                    .order_by(AnalysisRun.updated_at, AnalysisRun.id)
                    .limit(20)
                )
            )
        for aid in ids:
            with self.db.uow() as s:
                a = s.scalar(select(AnalysisRun).where(AnalysisRun.id == aid).with_for_update())
                if a and a.state in TERMINAL:
                    snapshot = s.get(AnalysisSnapshot, a.snapshot_id)
                    CallLedger(self.db, self.store, self.settings).settle_stopped(
                        s, a, snapshot.manifest_json
                    )

    def heartbeat(self, lease):
        try:
            with self.runtime.locked(lease) as locked:
                if locked is None:
                    return False
                s, a, t, m = locked
                t.lease_until = min(utcnow() + timedelta(seconds=30), a.deadline_at)
                return True
        except HubError:
            return False

    def commit_domain(self, lease, result):
        validate_contract("DomainResult", result)
        artifact = self.store.put_immutable(canonical(result).encode())
        with self.runtime.locked(lease) as locked:
            if locked is None:
                return False
            s, a, t, m = locked
            if (
                t.agent_id not in {"A03", "A09", "A06", "ADS_OPERATIONS"}
                or result["inputHash"] != a.request_hash
                or result["snapshotRef"] != lease.binding["snapshotRef"]
            ):
                raise HubError("DOMAIN_BINDING_MISMATCH", 409)
            if self.source_guard:
                self.source_guard(s, lease, result)
            t.output_ref, t.output_hash = artifact.path, artifact.content_hash
            t.state = "SUCCEEDED"
            t.completion_kind = "COMPLETE"
            t.lease_token = None
            t.lease_until = None
            t.checkpoint = {**t.checkpoint, "phase": "FINISH"}
            review = s.scalar(
                select(AgentTask)
                .where(AgentTask.analysis_id == a.id, AgentTask.agent_id == "A08")
                .with_for_update()
            )
            if result["dataStatus"] in {"MISSING", "INVALID"}:
                if review is not None:
                    review.state = "SKIPPED"
                a.state = "BLOCKED"
                a.stop_reason = (
                    ("REQUIRED_DATA_MISSING" if result["dataStatus"] == "MISSING" else "INVALID_DOMAIN_INPUT")
                    if m["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"} else
                    result["requiredGaps"][0]["description"][:64]
                    if result["requiredGaps"]
                    else "REQUIRED_DATA_MISSING"
                )
            elif result["dataStatus"] == "DENIED":
                review.state = "SKIPPED"
                a.state = "FAILED"
                a.stop_reason = "ACCESS_DENIED"
            elif m["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"} and review is None:
                from commerce_hub.contracts.performance import execution_mode
                if execution_mode(m["request"]) != "DETERMINISTIC" or result["explanation"] is not None:
                    raise HubError("EXECUTION_MODE_MISMATCH", 409)
                a.state, a.stop_reason = "SUCCEEDED", None
            elif result["semanticStatus"] != "VALIDATED":
                review.state = "SKIPPED"
                a.state = "DEGRADED"
                a.stop_reason = "RULES_ONLY"
            else:
                review.state = "READY"
            a.row_version += 1
            if a.state in TERMINAL and self.result_builder:
                view = self.result_builder(s, a, m, result)
                saved = self.store.put_immutable(canonical(view).encode())
                a.result_ref, a.result_hash = saved.path, saved.content_hash
            s.add(
                AuditEvent(
                    id=new_id(),
                    actor_id=a.actor_id,
                    analysis_id=a.id,
                    event_type="DOMAIN_COMMITTED",
                    reason_code=a.stop_reason or "DOMAIN_READY",
                    details_json={"agentId": t.agent_id, "dataStatus": result["dataStatus"]},
                )
            )
        return True

    def fail(self, lease, reason):
        with self.runtime.locked(lease, require_time=True, allow_revoked=True) as locked:
            if locked is None:
                return False
            s, a, t, m = locked
            self._stop(s, a, reason)
            return True

    def commit_review(self, lease, work):
        if self.review_finalizer is None:
            raise HubError("REVIEW_FINALIZER_NOT_CONFIGURED", 409)
        with self.runtime.locked(lease) as locked:
            if locked is None:
                return False
            s, a, t, m = locked
            if t.agent_id != "A08":
                raise HubError("REVIEW_BINDING_MISMATCH", 409)
            t.state = "SUCCEEDED"
            t.completion_kind = "COMPLETE"
            t.lease_token = None
            t.lease_until = None
            t.checkpoint = {**t.checkpoint, "phase": "FINISH"}
            view, outcome, candidate_digest = self.review_finalizer(s, lease, work, a, m)
            review_artifact = self.store.put_immutable(canonical(outcome).encode())
            t.output_ref, t.output_hash = review_artifact.path, review_artifact.content_hash
            rt = json.loads(canonical(a.runtime_json))
            rt["review"] = {
                "candidateDigest": candidate_digest,
                "decision": outcome["review"]["decision"],
                "outcomeRef": review_artifact.path,
            }
            self.runtime.save_runtime(a, rt)
            saved = self.store.put_immutable(canonical(view).encode())
            a.result_ref, a.result_hash = saved.path, saved.content_hash
            a.state = view["state"]
            a.stop_reason = view["stopReason"]
            s.add(
                AuditEvent(
                    id=new_id(),
                    actor_id=a.actor_id,
                    analysis_id=a.id,
                    event_type="REPORT_FINALIZED",
                    reason_code=a.stop_reason or "REVIEW_PASS",
                    details_json={
                        "candidateDigest": candidate_digest,
                        "simulation": a.provider_mode == "replay",
                    },
                )
            )
        return True

    async def _heartbeat_loop(self, lease):
        while True:
            await asyncio.sleep(10)
            if not self.heartbeat(lease):
                return

    async def execute(self, task_id=None):
        lease = task_id if isinstance(task_id, TaskLease) else self.claim_ready_task(task_id)
        if lease is None:
            return False
        pulse = asyncio.create_task(self._heartbeat_loop(lease))
        try:
            from commerce_hub.modules.analysis.runtime.graphs.task import run_task_graph

            await run_task_graph(self, lease)
        except HubError as e:
            self.fail(lease, e.code)
        finally:
            pulse.cancel()
            try:
                await pulse
            except asyncio.CancelledError:
                pass
        return True
