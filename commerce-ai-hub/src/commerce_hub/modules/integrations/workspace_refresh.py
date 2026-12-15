"""Durable, shared two-hour refresh of the workspace's read-only ERP snapshots."""

import asyncio
import logging
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert

from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.clock import digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role
from commerce_hub.infrastructure.mysql import Actor, AnalysisRun, WorkspaceRefresh

INTERVAL = timedelta(hours=2)
LEASE = timedelta(minutes=20)
RETRY = timedelta(minutes=5)
log = logging.getLogger(__name__)


class WorkspaceRefreshService:
    def __init__(self, container):
        self.c = container

    def owner_scope(self, viewer=None):
        """Run under the existing ERP mapping owner; never widen a caller's scope."""
        if self.c.settings.operations_source_mode == "erp-readonly":
            from .adapters.teaching_erp.operations import load_operations_profile
            profile = load_operations_profile()
            with self.c.db.uow() as session:
                owner = session.get(Actor, profile.get("actorId"))
                if (not owner or not owner.enabled or not has_role(owner, "ANALYST")
                        or owner.tenant_id != profile.get("tenantId")
                        or owner.environment != profile.get("environment")):
                    raise HubError("WORKSPACE_REFRESH_DENIED", 403)
                scope = AuthorizedScope(owner.id, owner.tenant_id, owner.environment,
                                        tuple(sorted(owner.store_ids)), owner.auth_epoch)
            if viewer and (viewer.tenant_id != scope.tenant_id
                           or viewer.environment != scope.environment
                           or not set(viewer.store_ids) & set(scope.store_ids)):
                raise HubError("WORKSPACE_REFRESH_DENIED", 403)
            return scope
        if viewer is None:
            return None
        CurrentAccess(self.c.db).check(viewer.to_wire())
        return viewer

    def key(self, scope):
        from .erp_connection import connection_id
        return digest([scope.tenant_id, scope.environment, connection_id(self.c.settings),
                       self.c.settings.operations_source_mode,
                       self.c.settings.replenishment_source_mode])

    def ensure(self, session, scope, now):
        key = self.key(scope)
        session.execute(insert(WorkspaceRefresh).values(
            id=key, actor_id=scope.actor_id, tenant_id=scope.tenant_id,
            environment=scope.environment, scope_hash=scope.to_wire()["scopeHash"],
            state="IDLE", trigger="scheduled", next_refresh_at=now,
            progress="等待首次刷新", result_json={},
        ).on_duplicate_key_update(id=key))
        return session.scalar(select(WorkspaceRefresh).where(WorkspaceRefresh.id == key).with_for_update())

    def wire(self, row):
        def stamp(value):
            return iso(value) if value else None
        return {
            "state": row.state, "runId": row.run_id, "trigger": row.trigger,
            "requestedAt": stamp(row.requested_at), "startedAt": stamp(row.started_at),
            "completedAt": stamp(row.completed_at), "nextRefreshAt": stamp(row.next_refresh_at),
            "intervalSeconds": int(INTERVAL.total_seconds()), "progress": row.progress,
            "errorCode": row.error_code,
        }

    def status(self, viewer):
        CurrentAccess(self.c.db).check(viewer.to_wire())
        scope = self.owner_scope(viewer)
        with self.c.db.uow() as session:
            row = self.ensure(session, scope, utcnow())
            return self.wire(row)

    def request(self, viewer):
        CurrentAccess(self.c.db).check(viewer.to_wire())
        scope = self.owner_scope(viewer)
        ids = self.store_ids(scope)
        with self.c.db.uow() as session:
            if not has_role(session.get(Actor, viewer.actor_id), "ANALYST"):
                raise HubError("ACTION_ROLE_DENIED", 403)
            # A subset account cannot trigger a capture of shops it cannot access.
            if not set(ids) <= set(viewer.store_ids):
                raise HubError("WORKSPACE_REFRESH_DENIED", 403)
            now = utcnow()
            row = self.ensure(session, scope, now)
            if row.state != "PENDING" and not (row.state == "RUNNING" and row.lease_until and row.lease_until > now):
                row.state, row.run_id, row.trigger = "PENDING", new_id(), "manual"
                row.requested_at, row.error_code, row.progress = now, None, "已安排刷新整个工作空间"
            return self.wire(row)

    def store_ids(self, scope):
        from .inventory import selected_stores
        return selected_stores(self.c, scope)

    def claim(self, scope):
        now = utcnow()
        with self.c.db.uow() as session:
            CurrentAccess(self.c.db).check(scope.to_wire(), session)
            row = self.ensure(session, scope, now)
            running = row.state == "RUNNING" and row.lease_until and row.lease_until > now
            if running or (row.state not in {"PENDING", "RUNNING"} and row.next_refresh_at > now):
                return None
            if row.state != "PENDING":
                row.run_id, row.trigger, row.requested_at = new_id(), "scheduled", now
            row.actor_id, row.scope_hash = scope.actor_id, scope.to_wire()["scopeHash"]
            row.state, row.started_at, row.lease_until = "RUNNING", now, now + LEASE
            row.error_code, row.progress = None, "正在读取各店铺最新数据"
            return row.id, row.run_id

    def progress(self, job, scope, text):
        with self.c.db.uow() as session:
            CurrentAccess(self.c.db).check(scope.to_wire(), session)
            row = session.scalar(select(WorkspaceRefresh).where(WorkspaceRefresh.id == job[0]).with_for_update())
            if not row or row.run_id != job[1] or row.state != "RUNNING":
                raise HubError("WORKSPACE_REFRESH_SUPERSEDED", 409)
            row.progress, row.lease_until = text, utcnow() + LEASE

    async def collect(self, job, scope):
        """Stage all remote reads first. Failed reads never publish half a batch."""
        if self.c.settings.operations_source_mode != "erp-readonly":
            return {"inventory": [], "operations": [], "reviews": None, "skus": []}
        from .adapters.teaching_erp.inventory import InventoryClient, collect_inventory
        from .adapters.teaching_erp.operations import load_operations_profile, capture_operations
        from .inventory import verify_inventory_origin
        from .product_reviews import capture_reviews

        ids = self.store_ids(scope)
        if not ids:
            raise HubError("INVENTORY_CAPTURE_REQUIRED", 409)
        today = utcnow().replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).date()
        start, end = (today - timedelta(days=30)).isoformat(), today.isoformat()
        self.progress(job, scope, "正在更新商品、库存和近 31 天销量")
        async with InventoryClient(self.c.settings) as client:
            inventory = await collect_inventory(
                client, load_operations_profile(), scope.to_wire(), ids, start, end,
                prefer_maintained_window=True,
            )
            await verify_inventory_origin(self.c, scope, inventory, client=client)
        operations = []
        for index, sid in enumerate(ids, 1):
            self.progress(job, scope, f"正在更新第 {index}/{len(ids)} 家店铺的供应、履约与售后数据")
            result = await capture_operations(self.c, scope, sid, start, end, publish=False)
            operations.append(result["bundle"])
        self.progress(job, scope, "正在更新各店铺的商品评论")
        reviews = await capture_reviews(self.c, scope, ids, None, None, publish=False)
        skus = []
        if self.c.settings.replenishment_source_mode == "erp-readonly" and "SA" in scope.store_ids:
            from .replenishment_capture import capture
            self.progress(job, scope, "正在更新商品补货参数")
            result = await capture(self.c, scope, publish=False)
            if result["failedSkus"]:
                raise HubError("WORKSPACE_SKU_REFRESH_INCOMPLETE", 409)
            skus = result["facts"]
        return {"inventory": inventory, "operations": operations, "reviews": reviews, "skus": skus}

    def publish(self, job, scope, staged):
        from .inventory import publish_inventory
        from .operations import publish_operations
        from .product_reviews import store_capture
        from .replenishment_capture import publish_skus

        with self.c.db.uow() as session:
            CurrentAccess(self.c.db).check(scope.to_wire(), session)
            row = session.scalar(select(WorkspaceRefresh).where(WorkspaceRefresh.id == job[0]).with_for_update())
            if row.run_id != job[1] or row.state != "RUNNING":
                raise HubError("WORKSPACE_REFRESH_SUPERSEDED", 409)
            inventory = [publish_inventory(self.c, scope, b, session) for b in staged["inventory"]]
            operations = [publish_operations(self.c, scope, b, session) for b in staged["operations"]]
            reviews = store_capture(self.c, scope, staged["reviews"], session) if staged["reviews"] else None
            publish_skus(self.c, scope, staged["skus"], session)
            row.result_json = {"inventory": inventory, "operations": operations,
                               "reviewCaptureId": reviews["captureId"] if reviews else None}
            row.progress, row.lease_until = "最新数据已保存，正在准备店铺核查结果", utcnow() + LEASE

    async def prepare_analyses(self, job, scope, staged):
        """Warm both standard shop views through the existing authorized analysis path."""
        from commerce_hub.entrypoints.api.routers.operations import AnalysisBody, request_for_operations, saved_analysis

        ids = []
        for bundle in staged["operations"]:
            for scenario in ("SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"):
                body = AnalysisBody(storeId=bundle["storeId"], scenario=scenario,
                                    question="核查当前业务记录中需要处理的问题")
                req = request_for_operations(self.c, scope, body)
                previous = saved_analysis(self.c, scope, body, bundle, req)
                result = previous or self.c.analyses.create(scope, req, f"refresh-{job[1]}-{bundle['storeId']}-{scenario}")
                ids.append(result["analysisId"])
        # The separate analysis worker remains available while this coroutine waits.
        for _ in range(600):
            if not ids:
                return
            self.progress(job, scope, "最新数据已保存，正在准备各店铺的核查结果")
            with self.c.db.uow() as session:
                states = list(session.scalars(select(AnalysisRun.state).where(AnalysisRun.id.in_(ids))))
            if len(states) == len(ids) and all(s in {"SUCCEEDED", "DEGRADED", "BLOCKED"} for s in states):
                return
            if "FAILED" in states or "CANCELLED" in states:
                raise HubError("WORKSPACE_ANALYSIS_REFRESH_FAILED", 409)
            await asyncio.sleep(1)
        raise HubError("WORKSPACE_ANALYSIS_REFRESH_TIMEOUT", 409)

    def finish(self, job, scope, error=None):
        now = utcnow()
        with self.c.db.uow() as session:
            if error is None:
                CurrentAccess(self.c.db).check(scope.to_wire(), session)
            row = session.scalar(select(WorkspaceRefresh).where(WorkspaceRefresh.id == job[0]).with_for_update())
            if row.run_id != job[1] or row.state != "RUNNING":
                return
            if error is None:
                row.completed_at, row.next_refresh_at = now, now + INTERVAL
                row.state, row.progress, row.error_code = "SUCCEEDED", "整个工作空间的数据已更新", None
            else:
                row.state, row.next_refresh_at = "FAILED", now + RETRY
                row.error_code, row.progress = error[:100], "本次刷新未完成，请重试；上次成功时间保持不变"
            row.lease_until = None

    async def tick(self):
        scope = self.owner_scope()
        if scope is None:
            with self.c.db.uow() as session:
                actor_ids = list(session.scalars(select(WorkspaceRefresh.actor_id).where(
                    WorkspaceRefresh.state.in_(["PENDING", "RUNNING"]))))
                actors = list(session.scalars(select(Actor).where(Actor.id.in_(actor_ids), Actor.enabled.is_(True))))
            scopes = [AuthorizedScope(a.id, a.tenant_id, a.environment, tuple(a.store_ids), a.auth_epoch)
                      for a in actors if has_role(a, "ANALYST")]
        else:
            scopes = [scope]
        worked = False
        for scope in scopes:
            job = self.claim(scope)
            if not job:
                continue
            worked = True
            try:
                staged = await self.collect(job, scope)
                self.publish(job, scope, staged)
                await self.prepare_analyses(job, scope, staged)
                self.finish(job, scope)
            except asyncio.CancelledError:
                self.finish(job, scope, "WORKSPACE_REFRESH_INTERRUPTED")
                raise
            except Exception as exc:
                code = getattr(exc, "code", "WORKSPACE_REFRESH_FAILED")
                log.warning("Workspace refresh failed: %s", code)
                self.finish(job, scope, code)
        return worked

    async def serve(self):
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Workspace refresh scheduler unavailable; retrying", exc_info=False)
            await asyncio.sleep(5)
