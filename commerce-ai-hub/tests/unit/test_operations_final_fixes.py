import json
import pytest
from commerce_hub.foundation.paths import ROOT
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.domain.operations.supply import analyze_supply
from commerce_hub.modules.domain.operations.service import analyze_service
from commerce_hub.modules.domain.operations.fulfillment import analyze_fulfillment
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import authorize_shared_supply


def sample():
    return json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))


ASOF = "2026-09-30T00:00:00+08:00"


def test_closed_short_receipt_is_not_future_supply():
    v = analyze_supply(sample(), ASOF)
    assert next(m["value"] for m in v["metrics"] if m["code"] == "net_unreceived_supply") == "0"
    assert any(f["code"] == "SHORT_RECEIPT" for f in v["findings"])


def test_partial_buckets_still_compare_available():
    b = sample()
    rows = b["resources"]["inventory"]["records"]
    for r in rows:
        r.pop("reserved", None)
    rows[0]["available"] = "8"
    rows[1]["available"] = "3"
    v = analyze_supply(b, ASOF)
    assert any(f["code"] == "INVENTORY_SYSTEM_DIFFERENCE" for f in v["findings"])
    assert next(m["value"] for m in v["metrics"] if m["code"] == "inventory_available") is None


def test_cancelled_return_refund_preserves_money_but_flags_state():
    b = sample()
    b["resources"]["returns"]["records"][0]["status"] = "CANCELLED"
    v = analyze_service(b, ASOF)
    assert any(f["code"] == "RETURN_STATE_CONFLICT" for f in v["findings"])
    assert next(m["value"] for m in v["metrics"] if m["code"] == "refund_net:CNY") == "120"


def test_cumulative_return_cannot_exceed_original_order():
    b = sample()
    r = b["resources"]["returns"]["records"][0]
    r["requestedQty"] = "10"
    r["receivedQty"] = "10"
    b["resources"]["returns"]["records"].append({**r, "id": "rt2"})
    assert any(f["code"] == "RETURN_ORDER_QUANTITY_CONFLICT" for f in analyze_service(b, ASOF)["findings"])


def test_unknown_tracking_does_not_manufacture_stall():
    b = sample()
    b["resources"]["trackingEvents"]["records"][0]["status"] = "MYSTERY"
    v = analyze_fulfillment(b, ASOF)
    assert not any(f["code"] in {"LOGISTICS_STALLED", "DELIVERY_OVERDUE"} for f in v["findings"])
    assert any(g["resource"] == "trackingEvents" for g in v["gaps"])


def test_cancelled_order_not_active_unshipped():
    b = sample()
    b["resources"]["orders"]["records"][0]["status"] = "CANCELLED"
    v = analyze_fulfillment(b, ASOF)
    assert next(m["value"] for m in v["metrics"] if m["code"] == "unshipped_quantity") == "0"


def test_shared_source_revocation_of_other_shop_denies_all_contributors():
    from tests.unit.test_operations_erp_adapter import profile

    p = profile()
    wire = {
        "actorId": "DEMO_A",
        "tenantId": "DEMO_TA",
        "environment": "sandbox",
        "storeIds": ["ERP_S1", "ERP_S2"],
    }
    shops = [
        {"id": r["erpStoreId"], "tenant_id": 1, **{k: r[k] for k in ("platform", "store_name", "site")}}
        for r in p["stores"]
    ]
    me = {"id": 7, "scope": {"shops": [1, 2]}}
    authorize_shared_supply(p, wire, me, shops, ["ERP_S1", "ERP_S2"])
    me["scope"]["shops"] = [1]
    with pytest.raises(HubError):
        authorize_shared_supply(p, wire, me, shops, ["ERP_S1", "ERP_S2"])


@pytest.mark.parametrize("fail", ["reviews", "feedback", "both"])
def test_capture_voc_failure_order_is_not_a_duplicate(monkeypatch, fail):
    import asyncio
    from types import SimpleNamespace
    from tests.unit.test_operations_erp_adapter import profile
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations as op
    from commerce_hub.modules.integrations import operations as publishing
    import commerce_hub.foundation.identity as identity

    p = profile()
    p["businessTimezone"] = "Asia/Shanghai"
    wire = {"actorId": "DEMO_A", "tenantId": "DEMO_TA", "environment": "sandbox", "storeIds": ["ERP_S1"]}
    scope = SimpleNamespace(to_wire=lambda: wire, tenant_id="DEMO_TA", environment="sandbox")
    monkeypatch.setattr(op, "load_operations_profile", lambda: p)
    monkeypatch.setattr(identity, "CurrentAccess", lambda db: SimpleNamespace(check=lambda wire: None))
    monkeypatch.setattr(publishing, "publish_operations", lambda c, scope, bundle: bundle)

    class Client:
        calls = 0

        async def me(self):
            return {"id": 7, "role": "administrator", "permissions": ["*"]}

        async def page(self, r):
            return [
                {
                    "id": 1,
                    "tenant_id": 1,
                    **{k: p["stores"][0][k] for k in ("platform", "store_name", "site")},
                }
            ]

        async def bounded_rows(self, r, q):
            if r == "sales-orders":
                return [
                    {"id": 1, "tenant_id": 1, "store_id": 1, "item_list": []},
                    {"id": 2, "tenant_id": 1, "store_id": 2, "item_list": []},
                ], True
            if r == "inventory":
                return [{"id": 3, "tenant_id": 1, "store_id": 1, "sku": "s1"}], True
            if r == "customer-voice":
                if fail in (q["kind"], "both"):
                    raise HubError("TEST_SOURCE_FAILURE", 409)
                return [
                    {
                        "id": 1 if q["kind"] == "reviews" else 2,
                        "store_id": 1,
                        "sku": "s1",
                        "created_at": "2026-09-01 01:00:00",
                        "body": "defect",
                    }
                ], True
            return [], True

    v = asyncio.run(
        op.capture_operations(SimpleNamespace(db=None, settings=__import__("commerce_hub.bootstrap.settings", fromlist=["Settings"]).Settings()), scope, "ERP_S1", "2026-09-01", "2026-09-30", Client())
    )
    group = v["resources"]["voices"]
    assert len(group["records"]) == (0 if fail == "both" else 1)
    assert group["status"] == ("UNAVAILABLE" if fail == "both" else "AVAILABLE")
    assert group["coverage"] == "PARTIAL"
    for name in ("orders", "inventory"):
        assert v["resources"][name]["coverage"] == "PARTIAL"
        assert v["resources"][name]["reason"] == "NORMALIZATION_IN_SCOPE_ROWS=1"


def test_normalization_loss_counts_only_in_scope_bad_rows():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import normalization_losses

    p = {"erpStoreId": 1, "store_name": "one"}
    raw = [
        {"id": 1, "tenant_id": 1, "store_id": 1, "item_list": []},
        {"id": 2, "tenant_id": 1, "store_id": 2, "item_list": []},
    ]
    assert normalization_losses("orders", raw, [], p, 1) == 1
    assert normalization_losses("inventory", [{"tenant_id": 1, "store_id": 1, "sku": "x"}], [], p, 1) == 1


def test_invalid_calendar_capture_is_a_domain_error(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import commerce_hub.foundation.identity as identity
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import capture_operations

    monkeypatch.setattr(identity, "CurrentAccess", lambda db: SimpleNamespace(check=lambda wire: None))
    with pytest.raises(HubError, match="OPERATIONS_WINDOW_INVALID"):
        asyncio.run(
            capture_operations(
                SimpleNamespace(db=None), SimpleNamespace(to_wire=lambda: {}), "S", "2026-02-31", "2026-03-01"
            )
        )
