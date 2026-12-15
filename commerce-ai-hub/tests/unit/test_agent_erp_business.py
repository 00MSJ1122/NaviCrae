import asyncio
import httpx
import pytest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.teaching_erp.pagination import read_pages
from commerce_hub.modules.integrations.adapters.teaching_erp.business import (
    project_returns,
    project_shipping,
    collect_business,
    project_transfers,
)
from commerce_hub.modules.domain.operations.erp_business import analyze_erp_supply
from commerce_hub.modules.integrations.adapters.replenishment.batch_reader import BatchErpClient
from tests.replenishment.test_erp_read_filters import _settings, TOKEN


def test_pagination_reads_beyond_two_pages_and_detects_duplicate():
    class Client:
        max_calls = 500
        max_seconds = 240
        duplicate = False

        async def _get(self, path, q):
            offset = q["offset"]
            rows = [{"id": i} for i in range(offset, min(offset + 100, 251))]
            if self.duplicate and offset == 100:
                rows[0]["id"] = 0
            return {"items": rows, "total": 251, "offset": offset, "limit": 100}

    c = Client()
    rows, complete, reason = asyncio.run(read_pages(c, "sales-orders", {}))
    assert len(rows) == 251 and complete and reason is None
    c.duplicate = True
    rows, complete, reason = asyncio.run(read_pages(c, "sales-orders", {}))
    assert not complete and reason == "SOURCE_PAGE_DUPLICATE"


def test_actual_refund_requires_matching_evidence_and_single_sku():
    profile = {"sourceTenantId": 1}
    p = {"erpStoreId": 1, "store_name": "one"}
    order = {"id": 1, "tenant_id": 1, "store_id": 1, "item_list": [{"sku": "S", "quantity": 2}]}
    row = {
        "id": 2,
        "order_id": 1,
        "state": "refunded",
        "currency": "CNY",
        "finance_id": 3,
        "refund_amount": 999,
        "item_list": [{"sku": "S", "quantity": 1}],
        "refund_view": {
            "evidence_status": "matched",
            "actual": {"amount": "12", "currency": "CNY"},
            "authorized": {"amount": "15", "currency": "CNY"},
        },
    }
    returned, refunds, loss = project_returns([row], [order], p, profile)
    assert refunds[0]["amount"] == "12" and returned[0]["authorizedAmount"] == "15"
    row["refund_view"]["evidence_status"] = "missing"
    assert project_returns([row], [order], p, profile)[1] == []
    row["refund_view"]["evidence_status"] = "matched"
    row["item_list"].append({"sku": "T", "quantity": 1})
    assert project_returns([row], [order], p, profile)[1] == []


def test_shipping_multisku_header_never_repeated_and_transfer_identity():
    profile = {"sourceTenantId": 1}
    p = {"erpStoreId": 1, "store_name": "one"}
    raw = {
        "id": 1,
        "tenant_id": 1,
        "store_name": "one",
        "shipped_qty": 100,
        "received_qty": 50,
        "item_list": [{"sku": "S", "quantity": 70}, {"sku": "T", "quantity": 30}],
    }
    rows = project_shipping([raw], p, profile, "fbaDeliveries")
    assert len(rows) == 2 and all(r["shippedQty"] is None and r["receivedQty"] is None for r in rows)
    transfers = project_transfers(
        [{"record_id": 7, "state": "received", "item_list": [{"sku": "S", "quantity": 4}]}], profile
    )
    assert transfers[0]["receivedQty"] == "4"


def test_new_supply_documents_feed_rules_without_consumer_pod_claim():
    row = {
        "id": "f1",
        "sku": "S",
        "quantity": "5",
        "shippedQty": "4",
        "receivedQty": "6",
        "updatedAt": "2026-09-29T00:00:00Z",
    }
    bundle = {
        "resources": {"fbaDeliveries": {"status": "AVAILABLE", "coverage": "COMPLETE", "records": [row]}}
    }
    result = analyze_erp_supply(bundle, "2026-09-30T00:00:00Z")
    assert any(f["code"] == "FBA_RECEIPT_EXCEEDS_SHIPMENT" for f in result["findings"])
    assert all(f["stage"] == "08" for f in result["findings"])
    row["updatedAt"] = "2026-10-01T00:00:00Z"
    assert analyze_erp_supply(bundle, "2026-09-30T00:00:00Z")["findings"] == []


def test_failed_business_source_is_unavailable_and_other_store_excluded():
    class Client:
        async def bounded_rows(self, name, q):
            if name == "shipping-plans":
                raise HubError("ERP_SOURCE_DENIED", 403)
            if name == "fba-delivery-orders":
                return [{"id": 1, "tenant_id": 1, "store_name": "two"}], True
            return [], True

    groups = asyncio.run(
        collect_business(
            Client(), {"sourceTenantId": 1}, {"erpStoreId": 1, "store_name": "one"}, [], [], False
        )
    )
    assert groups["shippingPlans"]["status"] == "UNAVAILABLE"
    assert groups["fbaDeliveries"]["records"] == []


@pytest.mark.asyncio
async def test_batch_reuses_pages_and_missing_stock_is_not_zero():
    seen = []

    def handler(request):
        if "oauth" in request.url.path:
            return httpx.Response(200, json=TOKEN)
        seen.append(str(request.url))
        return httpx.Response(
            200, json={"items": [{"id": 1, "sku": "S", "moq": 2}], "total": 1, "limit": 200, "offset": 0}
        )

    c = BatchErpClient(_settings(), http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await c.products("S")
    await c.products("S")
    assert len(seen) == 1
    with pytest.raises(Exception) as error:
        await c.balances("MISSING")
    assert "MISSING_INVENTORY" in str(error.value)
    await c._http.aclose()


def test_shared_grant_remains_separate_and_requires_global_source_authority():
    from tests.unit.test_operations_erp_adapter import profile
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import authorize_shared_supply

    p = profile()
    p["tenantSharedSupply"] = {
        "approvedBy": "USER_2026-11-14",
        "sourceTenantId": 1,
        "contributorStoreIds": ["ERP_S1", "ERP_S2"],
    }
    shops = [
        {"id": x["erpStoreId"], "tenant_id": 1, **{k: x[k] for k in ("platform", "store_name", "site")}}
        for x in p["stores"]
    ] + [{"id": 3, "tenant_id": 1}]
    wire = {
        "actorId": "DEMO_A",
        "tenantId": "DEMO_TA",
        "environment": "sandbox",
        "storeIds": ["ERP_S1", "ERP_S2"],
    }
    authorize_shared_supply(
        p, wire, {"id": 7, "role": "administrator", "permissions": ["*"]}, shops, ["ERP_S1", "ERP_S2"]
    )
    with pytest.raises(HubError):
        authorize_shared_supply(p, wire, {"id": 7, "scope": {"shops": [1, 2]}}, shops, ["ERP_S1", "ERP_S2"])


@pytest.mark.asyncio
async def test_unidentified_purchase_cannot_be_counted_for_every_sku():
    def handler(request):
        if "oauth" in request.url.path:
            return httpx.Response(200, json=TOKEN)
        return httpx.Response(
            200,
            json={
                "items": [{"id": 1, "status_text": "待到货", "pending_qty": 100}],
                "total": 1,
                "limit": 200,
                "offset": 0,
            },
        )

    c = BatchErpClient(_settings(), http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (await c.open_purchases("S"))["pending_qty"] is None
    assert (await c.open_purchases("T"))["pending_qty"] is None
    await c._http.aclose()
