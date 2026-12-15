from datetime import timedelta
from sqlalchemy import select
from commerce_hub.foundation.clock import new_id, utcnow, digest, iso
from commerce_hub.foundation.identity import CurrentAccess, has_role, is_workspace_admin
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import (
    Actor,
    AnalysisRun,
    ReplenishmentProposal,
    AuditEvent,
    ReplenishmentExecution,
)


class ReplenishmentProposals:
    def __init__(self, c):
        self.c = c

    def authorized(self, s, scope, pid, role=None):
        CurrentAccess(self.c.db).check(scope.to_wire(), s)
        row = s.scalar(select(ReplenishmentProposal).where(ReplenishmentProposal.id == pid).with_for_update())
        if not row:
            raise HubError("PROPOSAL_NOT_FOUND", 404)
        if (
            row.tenant_id != scope.tenant_id
            or row.environment != scope.environment
            or row.store_id not in scope.store_ids
        ):
            raise HubError("PROPOSAL_SCOPE_DENIED", 403)
        if role:
            actor = s.get(Actor, scope.actor_id)
            if not has_role(actor, role):
                raise HubError("ACTION_ROLE_DENIED", 403)
        return row

    def view(self, row, scope, session):
        p = row.plan
        actor = session.get(Actor, scope.actor_id)
        return {
            **p,
            "id": row.id,
            "analysisId": row.analysis_id,
            "state": row.state,
            "version": 1,
            "snapshotHash": row.snapshot_ref["manifestHash"],
            "parametersHash": digest(p),
            "confirmedBy": row.creator_id,
            "permissions": {
                "actorId": scope.actor_id,
                "admin": is_workspace_admin(actor),
                "approve": has_role(actor, "APPROVER"),
                "execute": has_role(actor, "EXECUTOR"),
            },
            "approvedBy": row.approver_id,
            "createdAt": iso(row.created_at),
            "expiresAt": iso(row.expires_at) if row.expires_at else None,
        }

    def create(self, scope, analysis_id, procurement=None):
        with self.c.db.uow() as s:
            a, m = self.c.analyses.authorize(s, scope, analysis_id)
            s.scalar(select(AnalysisRun).where(AnalysisRun.id == a.id).with_for_update())
            if m["request"]["scenario"] != "REPLENISHMENT":
                raise HubError("SCENARIO_MISMATCH", 409)
            if not has_role(s.get(Actor, scope.actor_id), "ANALYST"):
                raise HubError("ACTION_ROLE_DENIED", 403)
            old = s.scalar(
                select(ReplenishmentProposal).where(ReplenishmentProposal.analysis_id == analysis_id)
            )
            if old:
                return self.view(old, scope, s)
            if a.state not in {"SUCCEEDED", "DEGRADED"}:
                raise HubError("METRIC_NOT_READY", 409)
            _, domain = self.c.reports.load_domain(s, a.id)
            self.c.evidence.guard_for_analysis(s, a.id, m, domain)
            r = domain["replenishmentAssessment"]
            action = r["action"]
            if domain["dataStatus"] != "READY" or not action["eligible"] or not action["draftAmount"]:
                raise HubError("ACTION_BLOCKED", 409)
            fact = self.c.snapshots.read_fact(m["facts"][0], m["scope"], s)
            procurement = procurement or {}
            if m['sourceMode'] == 'erp-readonly':
                from decimal import Decimal, InvalidOperation
                required = ['purchaseUser', 'taxRate', 'freight', 'otherFee', 'plannedArrival']
                if any(procurement.get(k) is None or procurement[k] == '' for k in required):
                    raise HubError('PROCUREMENT_FIELDS_REQUIRED', 409, fields=required)
                for k in ['taxRate', 'freight', 'otherFee']:
                    try:
                        n = Decimal(str(procurement[k]))
                        if not n.is_finite() or n < 0:
                            raise InvalidOperation()
                    except (InvalidOperation, ValueError):
                        raise HubError('PROCUREMENT_FIELDS_REQUIRED', 409, fields=[k]) from None
            if m.get("inventoryContext"):
                for key, source in (("warehouseName", "warehouse"), ("supplierName", "supplierName")):
                    if procurement.get(key) and procurement[key] != fact.get(source):
                        raise HubError("MANUAL_INPUT_OVERRIDE_DENIED", 409)
            plan = {
                "sku": r["skuId"],
                "quantity": action["draftQuantity"],
                "amount": action["draftAmount"],
                "currency": action["currency"],
                "supplierName": procurement.get("supplierName") or fact.get("supplierName") or "待定供应商",
                "warehouseName": procurement.get("warehouseName") or fact.get("warehouse") or "待定仓库",
                "plannedArrival": procurement.get("plannedArrival") or fact.get("plannedArrival"),
                "sourceMode": m["sourceMode"],
                'connectionId': self.c.settings.erp_connection_id,
                'purchaseUser': procurement.get('purchaseUser'),
                'taxRate': procurement.get('taxRate'),
                'freight': procurement.get('freight'),
                'otherFee': procurement.get('otherFee'),
                "storeId": fact.get("storeId", m["facts"][0]["storeId"]),
                "warehouseId": fact.get("warehouseId"),
                "inputFields": r.get("inputFields", []),
                "manualInputAudit": fact.get("manualInputAudit"),
                "erpPlanFields": {
                    key: fact[source]
                    for key, source in {
                        "daily_sales": "dailyDemand",
                        "lead_days": "leadDays",
                        "safety_days": "safetyDays",
                        "moq": "moq",
                        "suggested_purchase_date": "suggestedPurchaseDate",
                        "stockout_date": "stockoutDate",
                    }.items()
                    if fact.get(source) is not None
                },
            }
            if m["sourceMode"] == "erp-readonly" and (
                plan["supplierName"] == "待定供应商" or plan["warehouseName"] == "待定仓库"
            ):
                raise HubError("PROCUREMENT_DETAILS_REQUIRED", 409)
            if self.c.settings.erp_connection_id != 'TEACHING_ERP' and m['sourceMode'] == 'erp-readonly':
                from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile
                source_profile = load_operations_profile()
                matches = [x for x in source_profile['stores'] if x['localStoreId'] == plan['storeId']]
                if len(matches) != 1 or source_profile.get('connectionId') != self.c.settings.erp_connection_id:
                    raise HubError('ERP_CONNECTION_MISMATCH', 409)
                plan.update(erpStoreId=matches[0]['erpStoreId'], erpStoreName=matches[0]['store_name'])
            row = ReplenishmentProposal(
                id=new_id(),
                analysis_id=a.id,
                tenant_id=scope.tenant_id,
                environment=scope.environment,
                store_id=m["facts"][0]["storeId"],
                creator_id=scope.actor_id,
                state="PENDING_APPROVAL",
                plan=plan,
                snapshot_ref={"snapshotId": a.snapshot_id, "manifestHash": digest(m)},
                scope_json=m["scope"],
            )
            s.add(row)
            s.flush()
            s.add(
                AuditEvent(
                    id=new_id(),
                    actor_id=scope.actor_id,
                    analysis_id=a.id,
                    event_type="PROPOSAL_CREATED",
                    reason_code="FROZEN_PARAMETERS",
                    details_json={"proposalId": row.id},
                )
            )
            return self.view(row, scope, s)

    def get(self, scope, pid):
        with self.c.db.uow() as s:
            row = self.authorized(s, scope, pid)
            view = self.view(row, scope, s)
            view["sourceCurrent"], view["sourceError"] = True, None
            try:
                manifest = self.c.snapshots.read(row.snapshot_ref, row.scope_json, s)
                view["inventoryContext"] = manifest.get("inventoryContext")
                from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

                guard_current(self.c.snapshots, manifest, s)
            except HubError as exc:
                view["sourceCurrent"], view["sourceError"] = False, exc.code
            execution = s.get(ReplenishmentExecution, pid)
            if execution:
                saved = execution.receipt
                created = saved.get("created", {})
                view["execution"] = {
                    "executionKey": execution.execution_key,
                    "idempotent": False,
                    "orderSn": created.get("order_sn"),
                    "poId": created.get("po_id"),
                    "erpStatus": created.get("status"),
                    "approvalNo": created.get("approval_no"),
                    "planId": saved.get("plan", {}).get("id"),
                    "planNo": saved.get("plan", {}).get("planNo"),
                    **saved,
                    "state": execution.state,
                }
            return view

    def approve(self, scope, pid):
        with self.c.db.uow() as s:
            row = self.authorized(s, scope, pid)
            actor = s.get(Actor, scope.actor_id)
            if row.creator_id == scope.actor_id and not is_workspace_admin(actor):
                raise HubError("APPROVER_MUST_DIFFER", 400)
            if not has_role(actor, "APPROVER"):
                raise HubError("ACTION_ROLE_DENIED", 403)
            if row.state != "PENDING_APPROVAL":
                raise HubError("PROPOSAL_STALE", 409)
            manifest = self.c.snapshots.read(row.snapshot_ref, row.scope_json, s)
            from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

            guard_current(self.c.snapshots, manifest, s)
            row.state = "APPROVED"
            row.approver_id = scope.actor_id
            row.expires_at = utcnow() + timedelta(hours=24)
            s.add(
                AuditEvent(
                    id=new_id(),
                    actor_id=scope.actor_id,
                    analysis_id=row.analysis_id,
                    event_type="PROPOSAL_APPROVED",
                    reason_code="WORKSPACE_ADMIN" if is_workspace_admin(actor) else "SECOND_ACTOR",
                    details_json={"proposalId": row.id},
                )
            )
            return self.view(row, scope, s)
