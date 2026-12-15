import asyncio
import copy
import pytest
from sqlalchemy import select, func
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.integrations.adapters.teaching_erp.pull import collect, publish
from tests.integration.test_erp_mapping import profile, order


class FakeSource:
    def __init__(self, change=False):
        self.change = change
        self.reads = 0

    async def me(self):
        return {"id": 7, "scope": None}

    async def page(self, r, q=None):
        if r == "store-authorizations":
            return [{"id": 9, "tenant_id": 1, "platform": "amazon", "store_name": "store-a", "site": "US"}]
        if r == "sales-orders":
            return [{"id": 1, "order_sn": "ORD-1"}]
        if r == "products":
            return [{"id": 3, "sku": "SKU1"}]
        return []

    async def detail(self, r, i):
        if r == "products":
            return {"id": 3, "sku": "SKU1", "tenant_id": 1}
        self.reads += 1
        o = copy.deepcopy(order())
        if self.change:
            o["updated_at"] = "2026-11-12T00:00:" + str(self.reads).zfill(2) + "Z"
        return o


def test_capture_is_complete_versioned_and_frozen(seeded):
    x = seeded
    data = asyncio.run(collect(FakeSource(), profile(), x.scope.to_wire(), "ORD-1"))
    ref = publish(x.db, x.store, x.scope, data)
    assert ref["sourceVersion"].startswith("observed-sha256:")
    assert data["captureCompletedAt"] >= data["captureStartedAt"]
    s = x.settings.model_copy(update={"source_mode": "erp-readonly"})
    from commerce_hub.modules.integrations.snapshots import SnapshotService

    request = copy.deepcopy(x.cases[3]["request"])
    request["asOf"] = data["captureCompletedAt"]
    from datetime import timedelta
    from commerce_hub.foundation.clock import iso, parse_time

    request["window"] = {
        "from": iso(parse_time(data["captureCompletedAt"]) - timedelta(days=1)),
        "to": data["captureCompletedAt"],
    }
    request["parameters"]["subjectOrderId"] = ref["sourceId"]
    snap = SnapshotService(x.db, x.store, s)
    frozen = snap.freeze(request, x.scope, s.release_id)
    manifest = snap.read(frozen, x.scope.to_wire())
    assert manifest["sourceMode"] == "erp-readonly" and manifest["knowledge"] == []
    assert manifest["policyRelease"]["returnRule"] is None
    assert snap.read_fact(manifest["facts"][0], x.scope.to_wire())["deliveredAt"] is None


def test_unstable_capture_never_publishes_partial_batch(seeded):
    source = FakeSource(change=True)
    with pytest.raises(HubError, match="ERP_SOURCE_CHANGED"):
        asyncio.run(collect(source, profile(), seeded.scope.to_wire(), "ORD-1"))
    assert source.reads == 4
    with seeded.db.uow() as s:
        assert (
            s.scalar(
                select(func.count()).select_from(FactRecord).where(FactRecord.source_system == "TEACHING_ERP")
            )
            == 0
        )
