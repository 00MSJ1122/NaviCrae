"""Read-only full-scope replenishment scan with real proposal states."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from commerce_hub.contracts.inventory import InventoryQuery
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.clock import utcnow, iso
from commerce_hub.foundation.identity import CurrentAccess, has_role, is_workspace_admin
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor, AnalysisRun, ReplenishmentProposal
from commerce_hub.modules.domain.data_quality import freshness
from commerce_hub.modules.domain.inventory.query import query_inventory
from commerce_hub.modules.domain.replenishment_queue import (
    APPROVAL_LABELS,
    replenishment_candidates,
    candidate_reason,
    queue_page,
)
from commerce_hub.modules.integrations.inventory import (
    selected_stores,
    load_bundles,
    verify_inventory_origin,
    combine_bundles,
    completed_bundles,
    bundle_version,
)


class ScanBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dateFrom: str
    dateTo: str
    storeIds: list[str] = Field(default_factory=list, max_length=10)
    warehouseIds: list[str] = Field(default_factory=list, max_length=100)
    keyword: str = Field(default="", max_length=200)
    safetyDays: int = Field(default=7, ge=0, le=30)
    page: int = Field(default=1, ge=1, le=100000)
    pageSize: int = Field(default=20, ge=1, le=100)
    approvalState: Literal[
        "ALL", "NOT_SUBMITTED", "PENDING_APPROVAL", "APPROVED", "EXECUTING", "EXECUTED", "REJECTED"
    ] = "ALL"

    @model_validator(mode="after")
    def valid_scope_and_dates(self):
        InventoryQuery(
            dateFrom=self.dateFrom,
            dateTo=self.dateTo,
            storeIds=self.storeIds,
            warehouseIds=self.warehouseIds,
            safetyDays=self.safetyDays,
        )
        return self


def queue_reader(c, scope):
    """Reviewers may read the same mapped stores; the ERP owner's binding stays intact."""
    CurrentAccess(c.db).check(scope.to_wire())
    if c.settings.operations_source_mode != "erp-readonly":
        return scope, True
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile

    profile = load_operations_profile()
    if profile.get("actorId") == scope.actor_id:
        return scope, True
    stores = {s["localStoreId"] for s in profile["stores"]}
    with c.db.uow() as session:
        actor = session.get(Actor, scope.actor_id)
        owner = session.get(Actor, profile.get("actorId"))
        if (
            not actor
            or not has_role(actor, "APPROVER")
            or profile.get("tenantId") != scope.tenant_id
            or profile.get("environment") != scope.environment
            or not stores <= set(scope.store_ids)
            or not owner
            or not owner.enabled
            or owner.tenant_id != scope.tenant_id
            or owner.environment != scope.environment
            or not stores <= set(owner.store_ids)
        ):
            raise HubError("INVENTORY_STORE_DENIED", 403)
        reader = AuthorizedScope(
            owner.id, owner.tenant_id, owner.environment, tuple(owner.store_ids), owner.auth_epoch
        )
    CurrentAccess(c.db).check(reader.to_wire())
    return reader, False


async def scan_configuration(c, scope):
    from .inventory import configuration

    reader, owner = queue_reader(c, scope)
    result = await configuration(c, reader)
    with c.db.uow() as session:
        actor = session.get(Actor, scope.actor_id)
        result["canCapture"] = owner and has_role(actor, "ANALYST")
    CurrentAccess(c.db).check(scope.to_wire())
    return result


async def scan(c, scope, body):
    reader, _ = queue_reader(c, scope)
    ids = selected_stores(c, reader, body.storeIds)
    if not set(ids) <= set(scope.store_ids):
        raise HubError("INVENTORY_STORE_DENIED", 403)
    if not ids:
        raise HubError("INVENTORY_CAPTURE_REQUIRED", 409)
    query = InventoryQuery(
        dateFrom=body.dateFrom,
        dateTo=body.dateTo,
        storeIds=ids,
        warehouseIds=body.warehouseIds,
        productName=body.keyword,
        safetyDays=body.safetyDays,
    )
    values, refs = load_bundles(c, reader, ids, body.dateFrom, body.dateTo)
    await verify_inventory_origin(c, reader, values)
    enriched = completed_bundles(c, reader, values, refs)
    all_rows = query_inventory(combine_bundles(enriched), query.model_dump(), paginate=False)
    source_fresh = c.settings.operations_source_mode != "erp-readonly" or all(
        freshness(b["capturedAt"], c.settings.replenishment_max_age_minutes)["status"] == "FRESH"
        for b in values
    )
    rows = replenishment_candidates(all_rows["rows"])
    versions = {sid: bundle_version(b, refs) for b in values for sid in b["storeIds"]}
    by_store = {sid: b for b in enriched for sid in b["storeIds"]}
    raw_by_store = {sid: b for b in values for sid in b["storeIds"]}
    proposals = {}
    candidate_keys = {(r["sku"], r["storeId"], str(r["warehouseId"])) for r in rows}
    from commerce_hub.modules.integrations.scoped_replenishment import guard_scoped

    with c.db.uow() as session:
        actor = session.get(Actor, scope.actor_id)
        permissions = {
            "actorId": scope.actor_id,
            "admin": is_workspace_admin(actor),
            "create": has_role(actor, "ANALYST"),
            "approve": has_role(actor, "APPROVER"),
            "execute": has_role(actor, "EXECUTOR"),
        }
        saved = session.scalars(
            select(ReplenishmentProposal)
            .where(
                ReplenishmentProposal.tenant_id == scope.tenant_id,
                ReplenishmentProposal.environment == scope.environment,
                ReplenishmentProposal.store_id.in_(ids),
            )
            .order_by(ReplenishmentProposal.created_at.desc(), ReplenishmentProposal.id.desc())
        )
        for proposal in saved:
            p = proposal.plan
            if p.get("sourceMode") != c.settings.replenishment_source_mode:
                continue
            if p.get("connectionId", "TEACHING_ERP") != c.settings.erp_connection_id:
                continue
            key = (p.get("sku"), p.get("storeId", proposal.store_id), str(p.get("warehouseId") or ""))
            if key in proposals or key not in candidate_keys:
                continue
            # Proposal visibility is scoped by store, just like the existing proposal API.
            try:
                manifest = c.snapshots.read(proposal.snapshot_ref, proposal.scope_json, session)
            except HubError as exc:
                if exc.code not in {"ACCESS_REVOKED", "SNAPSHOT_DENIED"}:
                    raise
                manifest = {}
            context = manifest.get("inventoryContext") or {}
            current = bool(
                source_fresh
                and context
                and context.get("dateFrom") == body.dateFrom
                and context.get("dateTo") == body.dateTo
                and context.get("safetyDays") == body.safetyDays
            )
            if current:
                try:
                    guard_scoped(c.snapshots, manifest, session,
                        current=(raw_by_store[key[1]], refs, by_store[key[1]]))
                except HubError:
                    current = False
            run = session.get(AnalysisRun, proposal.analysis_id)
            proposals[key] = {
                "id": proposal.id,
                "analysisId": proposal.analysis_id,
                "state": proposal.state,
                "sourceCurrent": current,
                "analysisReadable": bool(manifest and run and (permissions["admin"] or run.actor_id == scope.actor_id)
                    and set(manifest["scope"]["storeIds"]) <= set(scope.store_ids)),
                "canApprove": permissions["approve"]
                and (permissions["admin"] or proposal.creator_id != scope.actor_id) and current,
                "canExecute": permissions["execute"]
                and current
                and bool(proposal.expires_at and proposal.expires_at > utcnow()),
            }
    result = []
    for row in rows:
        saved = proposals.get((row["sku"], row["storeId"], str(row["warehouseId"])))
        state = saved["state"] if saved else "NOT_SUBMITTED"
        context = {
            "storeId": row["storeId"],
            "warehouseId": row["warehouseId"],
            "sourceVersion": versions[row["storeId"]],
            "dateFrom": body.dateFrom,
            "dateTo": body.dateTo,
            "safetyDays": body.safetyDays,
        }
        result.append(
            {
                **row,
                "reason": candidate_reason(row),
                "inventoryContext": context,
                "approvalState": state,
                "approvalLabel": APPROVAL_LABELS.get(state, "待核对"),
                "proposal": saved,
            }
        )
    summary = {
        "scannedRows": all_rows["pagination"]["totalRows"],
        "candidateRows": len(result),
        "candidateSkus": len({r["sku"] for r in result}),
        "pendingApproval": sum(r["approvalState"] == "PENDING_APPROVAL" for r in result),
        "notSubmitted": sum(r["approvalState"] == "NOT_SUBMITTED" for r in result),
    }
    items, pagination = queue_page(result, body.page, body.pageSize, body.approvalState)
    # Never return mixed versions if a new capture finished during the scan.
    _, latest = load_bundles(c, reader, ids, body.dateFrom, body.dateTo)
    if [r["version"] for r in latest] != [r["version"] for r in refs]:
        raise HubError("SOURCE_CHANGED", 409)
    CurrentAccess(c.db).check(reader.to_wire())
    CurrentAccess(c.db).check(scope.to_wire())
    return {
        "items": items,
        "pagination": pagination,
        "summary": summary,
        "permissions": permissions,
        "scannedAt": iso(utcnow()),
        "capturedAt": all_rows["source"]["capturedAt"],
        "salesWindow": all_rows["source"]["salesWindow"],
        "freshness": freshness(
            min(b["capturedAt"] for b in values), c.settings.replenishment_max_age_minutes
        ),
        "businessWrites": 0,
        "modelCalls": 0,
    }
