"""Explicit, authorized read-only ERP SKU publication into immutable facts."""

from commerce_hub.modules.integrations.erp_connection import erp_system
from sqlalchemy import select
from contextlib import nullcontext
from commerce_hub.foundation.clock import canonical, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.integrations.adapters.replenishment.batch_reader import BatchErpClient
from commerce_hub.modules.integrations.adapters.replenishment.erp_snapshot_reader import (
    ErpSnapshotReader,
    _plain,
)


def publish_skus(c, scope, facts, session=None):
    with (nullcontext(session) if session is not None else c.db.uow()) as s:
        CurrentAccess(c.db).check(scope.to_wire(), s)
        for fact in facts:
            artifact = c.store.put_immutable(canonical(_plain(fact)).encode())
            row = s.scalar(select(FactRecord).where(
                FactRecord.tenant_id == scope.tenant_id,
                FactRecord.environment == scope.environment,
                FactRecord.source_system == erp_system(c.settings, "SKU"),
                FactRecord.source_id == fact["sku"],
                FactRecord.source_version == artifact.content_hash,
            ))
            if row is None:
                row = FactRecord(
                    id=new_id(), tenant_id=scope.tenant_id, environment=scope.environment,
                    store_id="SA", source_system=erp_system(c.settings, "SKU"),
                    source_id=fact["sku"], source_version=artifact.content_hash,
                    kind="SKU", payload_ref=artifact.path, content_hash=artifact.content_hash,
                    observed_at=utcnow(),
                )
                s.add(row)
            elif row.revoked:
                raise HubError("SOURCE_REVOKED", 403)
            row.observed_at = utcnow()


async def capture(c, scope, reader=None, *, publish=True):
    CurrentAccess(c.db).check(scope.to_wire())
    if (
        c.settings.replenishment_source_mode != "erp-readonly"
        or scope.tenant_id != "DEMO_TA"
        or scope.environment != "sandbox"
        or "SA" not in scope.store_ids
    ):
        raise HubError("ERP_CAPTURE_SCOPE_DENIED", 403)
    allowed = tuple(x.strip() for x in c.settings.rp_erp_skus.split(",") if x.strip())
    own = reader is None
    reader = reader or ErpSnapshotReader(
        BatchErpClient(c.replenishment_erp_options()), allowed, c.settings.rp_erp_as_of
    )
    if not set(reader.skus) <= set(allowed):
        raise HubError("SKU_SCOPE_DENIED", 403)
    try:
        ref = await reader.warm()
        if ref.as_of is None:
            raise HubError("ERP_ASOF_REQUIRED", 409)
        facts = []
        for sku in reader.list_skus():
            snap = reader.load(sku)
            fact = {
                **snap.extra,
                "sku": sku,
                "warehouse": snap.warehouse,
                "available": snap.available,
                "existingSupply": snap.existing_supply,
                "dailyDemand": snap.daily_demand,
                "leadDays": snap.lead_days,
                "safetyDays": snap.safety_days,
                "moq": snap.moq,
                "pack": snap.pack,
                "unitCost": snap.unit_cost,
                "supplierName": snap.supplier_name,
                "arrivalDay": snap.arrival_day,
                "firstShortageDay": snap.first_shortage_day,
                "quality": snap.quality,
                "buckets": snap.buckets,
                "dataAsOf": iso(ref.as_of),
            }
            facts.append(fact)
        if publish:
            publish_skus(c, scope, facts)
        return {
            **({} if publish else {"facts": facts}),
            "publishedSkus": len(facts) if publish else 0, "configuredSkus": len(allowed),
            "failedSkus": sorted(set(allowed) - set(reader.list_skus())),
            "failureReasons": getattr(reader, "errors", {}),
            "httpCalls": getattr(reader.client, "calls", None),
            "dataAsOf": iso(ref.as_of), "businessWrites": 0,
            "normalization": reader.client.normalization.report(
                lambda resource, row: row.get("sku") in allowed
            ) if hasattr(reader.client, "normalization") else None,
        }
    finally:
        if own:
            await reader.client.aclose()
