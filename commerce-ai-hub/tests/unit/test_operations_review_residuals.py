from tests.unit.test_operations_final_fixes import sample, ASOF
from commerce_hub.modules.domain.operations.supply import analyze_supply
from commerce_hub.modules.domain.operations.service import analyze_service
from commerce_hub.modules.domain.operations.fulfillment import analyze_fulfillment
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_orders


def test_final_po_shortfall_is_reported_without_expected_supply():
    b = sample()
    b["resources"]["purchaseOrders"]["records"][0]["status"] = "FINAL"
    for row in b["resources"]["receipts"]["records"]:
        row.pop("final", None)
    v = analyze_supply(b, ASOF)
    assert any(f["code"] == "SHORT_RECEIPT" for f in v["findings"])
    assert next(m["value"] for m in v["metrics"] if m["code"] == "net_unreceived_supply") == "0"


def test_received_return_with_zero_physical_receipt_flags_state():
    b = sample()
    b["resources"]["returns"]["records"][0].update(status="RECEIVED", requestedQty="1", receivedQty="0")
    v = analyze_service(b, ASOF)
    assert any(f["code"] == "RETURN_STATE_CONFLICT" for f in v["findings"])
    assert next(m["value"] for m in v["metrics"] if m["code"] == "return_received_quantity") == "0"


def test_old_unknown_tracking_does_not_hide_later_confirmed_delivery_conflict():
    b = sample()
    b["resources"]["orders"]["records"][0]["quantity"] = "3"
    events = b["resources"]["trackingEvents"]["records"]
    events[0]["status"] = "MYSTERY"
    events.append(
        {
            **events[0],
            "id": "delivered-later",
            "status": "DELIVERED",
            "occurredAt": "2026-09-29T00:00:00+08:00",
        }
    )
    v = analyze_fulfillment(b, ASOF)
    assert any(f["code"] == "DELIVERY_STATUS_CONFLICT" for f in v["findings"]), v
    assert not any(f["code"] in {"LOGISTICS_STALLED", "DELIVERY_OVERDUE"} for f in v["findings"])
    assert any(g["resource"] == "trackingEvents" for g in v["gaps"])


def test_explicit_source_cancel_overrides_unfulfilled_state():
    rows = project_orders(
        [
            {
                "id": 1,
                "tenant_id": 1,
                "store_id": 1,
                "status_text": "已取消",
                "fulfillment_status": "unfulfilled",
                "item_list": [{"sku": "s", "quantity": 1}],
            }
        ],
        {"erpStoreId": 1, "store_name": "one"},
        1,
    )
    assert rows[0]["status"] == "CANCELLED"


def test_selected_shop_capture_omits_shared_when_other_contributor_revoked(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from tests.unit.test_operations_erp_adapter import profile
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations as op
    from commerce_hub.modules.integrations import operations as publishing
    import commerce_hub.foundation.identity as identity

    p = profile()
    p["businessTimezone"] = "Asia/Shanghai"
    wire = {
        "actorId": "DEMO_A",
        "tenantId": "DEMO_TA",
        "environment": "sandbox",
        "storeIds": ["ERP_S1", "ERP_S2"],
    }
    scope = SimpleNamespace(to_wire=lambda: wire, tenant_id="DEMO_TA", environment="sandbox")
    monkeypatch.setattr(op, "load_operations_profile", lambda: p)
    monkeypatch.setattr(identity, "CurrentAccess", lambda db: SimpleNamespace(check=lambda wire: None))
    monkeypatch.setattr(publishing, "publish_operations", lambda c, scope, bundle: bundle)

    class Client:
        calls = 0

        async def me(self):
            return {"id": 7, "scope": {"shops": [1]}}

        async def page(self, r):
            return [
                {
                    "id": x["erpStoreId"],
                    "tenant_id": 1,
                    **{k: x[k] for k in ("platform", "store_name", "site")},
                }
                for x in p["stores"]
            ]

        async def bounded_rows(self, r, q):
            assert r not in {"purchase-orders", "inbound-orders"}
            if r == "sales-orders":
                return [
                    {
                        "id": 1,
                        "tenant_id": 1,
                        "store_id": 1,
                        "fulfillment_status": "unfulfilled",
                        "item_list": [{"sku": "s", "quantity": 1}],
                    }
                ], True
            return [], True

    v = asyncio.run(
        op.capture_operations(SimpleNamespace(db=None, settings=__import__("commerce_hub.bootstrap.settings", fromlist=["Settings"]).Settings()), scope, "ERP_S1", "2026-09-01", "2026-09-30", Client())
    )
    assert len(v["resources"]["orders"]["records"]) == 1
    assert v["sharedStoreIds"] == []
    assert v["resources"]["purchaseOrders"]["status"] == "UNAVAILABLE"
    assert v["resources"]["purchaseOrders"]["reason"] == "SHARED_CONTRIBUTOR_NOT_AUTHORIZED"
