from decimal import Decimal
from dataclasses import asdict, replace
from commerce_hub.foundation.clock import utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import has_role, is_workspace_admin
from commerce_hub.infrastructure.mysql import ReplenishmentExecution, Actor
from commerce_hub.modules.execution.adapters.actions.erp import PurchasePlan


class ReplenishmentExecutions:
    def __init__(self, c):
        self.c = c

    async def execute(self, scope, pid):
        if not self.c.settings.rp_erp_write_enabled:
            raise HubError("ERP_WRITE_DISABLED", 403)
        with self.c.db.uow() as s:
            p = self.c.proposals.authorized(s, scope, pid, "EXECUTOR")
            old = s.get(ReplenishmentExecution, pid)
            if old:
                if old.state == "SUCCEEDED":
                    return {**old.receipt, "idempotent": True}
                raise HubError("EXECUTION_RECONCILIATION_REQUIRED", 409)
            if (
                p.state != "APPROVED"
                or not p.approver_id
                or not p.expires_at
                or p.expires_at <= utcnow()
            ):
                raise HubError("PROPOSAL_STALE", 409)
            creator = s.get(Actor, p.creator_id)
            approver = s.get(Actor, p.approver_id)
            if (
                not creator
                or not creator.enabled
                or not approver
                or not approver.enabled
                or not has_role(approver, "APPROVER")
                or approver.tenant_id != p.tenant_id
                or approver.environment != p.environment
                or p.store_id not in approver.store_ids
                or p.approver_id == p.creator_id and not is_workspace_admin(approver)
            ):
                raise HubError("APPROVAL_ACCESS_REVOKED", 403)
            manifest = self.c.snapshots.read(p.snapshot_ref, p.scope_json, s)
            from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

            guard_current(self.c.snapshots, manifest, s)
            execution_key = p.id + "-v1"
            plan = dict(p.plan)
            if manifest["sourceMode"] != self.c.settings.replenishment_source_mode:
                raise HubError("ERP_SOURCE_REQUIRED", 409)
            if manifest["sourceMode"] == "erp-readonly" and not manifest.get('inventoryContext') and plan["sku"] not in {
                sku.strip() for sku in self.c.settings.rp_erp_skus.split(",")
            }:
                raise HubError("SKU_SCOPE_DENIED", 403)
            if plan.get('connectionId', 'TEACHING_ERP') != self.c.settings.erp_connection_id:
                raise HubError('ERP_CONNECTION_MISMATCH', 409)
            if any(plan.get(k) is None or plan[k] == '' for k in ['purchaseUser', 'taxRate', 'freight', 'otherFee']):
                raise HubError('PROCUREMENT_FIELDS_REQUIRED', 409)
            if (
                not plan.get("supplierName", "").strip()
                or plan["supplierName"] == "待定供应商"
                or not plan.get("warehouseName", "").strip()
                or plan["warehouseName"] == "待定仓库"
            ):
                raise HubError("PROCUREMENT_DETAILS_REQUIRED", 409)
            quantity = Decimal(plan["quantity"])
            if not quantity.is_finite() or quantity <= 0 or quantity != quantity.to_integral_value():
                raise HubError("ERP_PLAN_INVALID", 409)
            purchase = PurchasePlan(
                sku=plan["sku"],
                supplier_name=plan["supplierName"],
                warehouse_name=plan["warehouseName"],
                quantity=quantity,
                unit_price=Decimal(plan["amount"]) / quantity,
                purchase_user=plan['purchaseUser'],
                currency=plan["currency"],
                planned_arrival=plan.get("plannedArrival"),
                tax_rate=float(plan['taxRate']),
                freight=Decimal(plan['freight']),
                other_fee=Decimal(plan['otherFee']),
                store_id=plan.get('erpStoreId'),
                store_name=plan.get('erpStoreName'),
                warehouse_id=int(plan['warehouseId']) if plan.get('warehouseId') is not None else None,
            )
        from commerce_hub.modules.integrations.replenishment_preflight import verify_before_submit

        preflight = await verify_before_submit(self.c, scope, manifest, plan)
        self._guard_submission(scope, pid)
        adapter = self.c.erp_action_adapter()
        with self.c.db.uow() as s:
            p = self.c.proposals.authorized(s, scope, pid, "EXECUTOR")
            old = s.get(ReplenishmentExecution, pid)
            if old or p.state != "APPROVED":
                raise HubError("EXECUTION_RECONCILIATION_REQUIRED", 409)
            guard_current(self.c.snapshots, manifest, s)
            s.add(
                ReplenishmentExecution(
                    proposal_id=pid,
                    execution_key=execution_key,
                    state="RUNNING",
                    receipt={"phase": "PLAN_SENT", "preflight": preflight},
                )
            )
            p.state = "EXECUTING"
        erp_plan = None
        try:
            erp_plan = await adapter.create_plan(
                replace(purchase, extra=plan.get("erpPlanFields", {})), execution_key
            )
            with self.c.db.uow() as s:
                record = s.get(ReplenishmentExecution, pid)
                record.receipt = {"phase": "PLAN_CREATED", "plan": erp_plan}
            purchase = replace(purchase, source_plan_no=erp_plan["planNo"])
            self._guard_submission(scope, pid)
            with self.c.db.uow() as s:
                s.get(ReplenishmentExecution, pid).receipt = {"phase": "CREATE_SENT", "plan": erp_plan}
            receipt = await adapter.create(purchase, execution_key)
            receipt = receipt.evolve(plan_id=erp_plan["id"], plan_no=erp_plan["planNo"])
            # Persist the create receipt before submitting: a crash never blindly creates again.
            with self.c.db.uow() as s:
                record = s.get(ReplenishmentExecution, pid)
                record.receipt = {"phase": "CREATED", "plan": erp_plan, "created": asdict(receipt)}
            self._guard_submission(scope, pid)
            with self.c.db.uow() as s:
                record = s.get(ReplenishmentExecution, pid)
                record.receipt = {"phase": "SUBMIT_SENT", "plan": erp_plan, "created": asdict(receipt)}
            receipt = await adapter.submit(receipt)
            body = {
                "executionKey": execution_key,
                "state": "SUCCEEDED",
                "idempotent": False,
                "orderSn": receipt.order_sn,
                "poId": receipt.po_id,
                "erpStatus": receipt.status,
                "approvalNo": receipt.approval_no,
                "planId": receipt.plan_id,
                "planNo": receipt.plan_no,
                "error": None,
                "preflight": preflight,
            }
            with self.c.db.uow() as s:
                record = s.get(ReplenishmentExecution, pid)
                record.state = "SUCCEEDED"
                record.receipt = body
                self.c.proposals.authorized(s, scope, pid).state = "EXECUTED"
            return body
        except Exception as exc:
            with self.c.db.uow() as s:
                record = s.get(ReplenishmentExecution, pid)
                record.state = "UNKNOWN"
                record.receipt = {**record.receipt, "error": getattr(exc, "code", "ERP_RESULT_UNCERTAIN")}
            raise HubError("EXECUTION_RECONCILIATION_REQUIRED", 409) from None
        finally:
            if hasattr(adapter, "_c"):
                await adapter._c.aclose()

    def _guard_submission(self, scope, pid):
        with self.c.db.uow() as s:
            proposal = self.c.proposals.authorized(s, scope, pid, "EXECUTOR")
            approver = s.get(Actor, proposal.approver_id)
            creator = s.get(Actor, proposal.creator_id)
            if (
                not approver
                or not approver.enabled
                or not has_role(approver, "APPROVER")
                or approver.tenant_id != proposal.tenant_id
                or approver.environment != proposal.environment
                or proposal.store_id not in approver.store_ids
                or proposal.approver_id == proposal.creator_id and not is_workspace_admin(approver)
                or not creator
                or not creator.enabled
            ):
                raise HubError("APPROVAL_ACCESS_REVOKED", 403)
            if proposal.expires_at <= utcnow():
                raise HubError("PROPOSAL_STALE", 409)
            manifest = self.c.snapshots.read(proposal.snapshot_ref, proposal.scope_json, s)
            from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

            guard_current(self.c.snapshots, manifest, s)

    async def reconcile(self, scope, pid):
        """Read-only recovery: never retry an uncertain create or submit."""
        with self.c.db.uow() as s:
            proposal = self.c.proposals.authorized(s, scope, pid, "EXECUTOR")
            plan = dict(proposal.plan)
            record = s.get(ReplenishmentExecution, pid)
            if not record:
                raise HubError("EXECUTION_NOT_FOUND", 404)
            if record.state == "SUCCEEDED":
                return {**record.receipt, "idempotent": True}
            key, saved = record.execution_key, dict(record.receipt)
        adapter = self.c.erp_action_adapter()
        try:
            quantity = Decimal(plan["quantity"])
            purchase = PurchasePlan(
                sku=plan["sku"],
                supplier_name=plan["supplierName"],
                warehouse_name=plan["warehouseName"],
                quantity=quantity,
                unit_price=Decimal(plan["amount"]) / quantity,
                purchase_user=scope.actor_id,
                currency=plan["currency"],
                planned_arrival=plan.get("plannedArrival"),
                source_plan_no=saved.get("plan", {}).get("planNo"),
            )
            erp_plan = saved.get("plan")
            if not erp_plan:
                erp_plan = await adapter.reconcile_plan(purchase, key)
                if not erp_plan:
                    raise HubError("EXECUTION_RECONCILIATION_REQUIRED", 409)
                saved["plan"] = erp_plan
                with self.c.db.uow() as s:
                    s.get(ReplenishmentExecution, pid).receipt = saved
            purchase = replace(purchase, source_plan_no=erp_plan["planNo"])
            found = await adapter.reconcile(key, po_id=saved.get("created", {}).get("po_id"), plan=purchase)
            if found["state"] != "SUBMITTED":
                raise HubError("EXECUTION_RECONCILIATION_REQUIRED", 409)
            body = {
                "executionKey": key,
                "state": "SUCCEEDED",
                "idempotent": True,
                "orderSn": found["order_sn"],
                "poId": found["po_id"],
                "erpStatus": found["erp_status"],
                "approvalNo": found.get("approval_no"),
                "planId": saved.get("plan", {}).get("id"),
                "planNo": saved.get("plan", {}).get("planNo"),
                "error": None,
            }
            with self.c.db.uow() as s:
                p = self.c.proposals.authorized(s, scope, pid, "EXECUTOR")
                record = s.get(ReplenishmentExecution, pid)
                record.state, record.receipt, p.state = "SUCCEEDED", body, "EXECUTED"
            return body
        finally:
            if hasattr(adapter, "_c"):
                await adapter._c.aclose()
