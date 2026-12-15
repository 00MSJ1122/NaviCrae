import copy
from contextlib import contextmanager
from sqlalchemy import select
from commerce_hub.bootstrap.releases import contracts
from commerce_hub.foundation.clock import utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.mysql import (
    AnalysisRun,
    AnalysisSnapshot,
    AgentTask,
    FactRecord,
    KnowledgeDocument,
)

TERMINAL = {"SUCCEEDED", "BLOCKED", "DEGRADED", "FAILED"}


class RuntimeStore:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings

    def rows(self, s, task_id, allow_revoked=False):
        pre = s.execute(select(AgentTask.analysis_id).where(AgentTask.id == task_id)).scalar_one_or_none()
        if not pre:
            raise HubError("TASK_NOT_FOUND", 404)
        snap_id = s.execute(select(AnalysisRun.snapshot_id).where(AnalysisRun.id == pre)).scalar_one()
        snap = s.get(AnalysisSnapshot, snap_id)
        manifest = snap.manifest_json
        try:
            CurrentAccess(self.db).check(manifest["scope"], s)
        except HubError:
            if not allow_revoked:
                raise
        # Lock the small frozen read set before analysis/task, in deterministic kind/ID order.
        for cls, refs in ((FactRecord, manifest["facts"]), (KnowledgeDocument, manifest["knowledge"])):
            for ref in sorted(refs, key=lambda r: r["id"]):
                s.scalar(select(cls).where(cls.id == ref["id"]).with_for_update())
        analysis = s.scalar(select(AnalysisRun).where(AnalysisRun.id == pre).with_for_update())
        task = s.scalar(select(AgentTask).where(AgentTask.id == task_id).with_for_update())
        return analysis, task, manifest

    def valid_fence(self, a, t, binding, require_time=True):
        now = utcnow()
        return (
            a.id == binding["analysisId"]
            and t.id == binding["taskId"]
            and t.agent_id == binding["agentId"]
            and a.scope_hash == binding["scope"]["scopeHash"]
            and a.actor_id == binding["scope"]["actorId"]
            and a.capability_release_id == binding["capabilityReleaseId"]
            and a.state == "RUNNING"
            and t.state == "RUNNING"
            and t.plan_version == binding["planVersion"]
            and t.attempt == binding["attempt"]
            and t.lease_token == binding["leaseToken"]
            and (
                not require_time
                or (t.lease_until and t.lease_until > now and a.deadline_at and a.deadline_at > now)
            )
        )

    @contextmanager
    def locked(self, lease, require_time=True, allow_revoked=False):
        with self.db.uow() as s:
            a, t, m = self.rows(s, lease.binding["taskId"], allow_revoked)
            if lease.binding["scope"] != m["scope"] or not self.valid_fence(
                a, t, lease.binding, require_time
            ):
                yield None
            else:
                self.settings.check_release(a.provider_mode, a.capability_release_id)
                yield s, a, t, m

    def save_runtime(self, a, value):
        contracts().validate(None, value, "cx-runtime")
        a.runtime_json = value
        a.row_version += 1

    def mutate(self, lease, fn):
        with self.locked(lease) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            s, a, t, m = locked
            value = copy.deepcopy(a.runtime_json)
            result = fn(value, a, t)
            self.save_runtime(a, value)
            return result
