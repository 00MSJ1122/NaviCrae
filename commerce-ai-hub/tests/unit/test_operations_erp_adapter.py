import pytest
from commerce_hub.foundation.errors import HubError


def profile():
    return {
        "approvedBy": "USER_2026-11-13",
        "actorId": "DEMO_A",
        "tenantId": "DEMO_TA",
        "environment": "sandbox",
        "sourceTenantId": 1,
        "sourceActorId": 7,
        "stores": [
            {
                "localStoreId": "ERP_S1",
                "erpStoreId": 1,
                "platform": "Amazon",
                "store_name": "shop-one",
                "site": "美国",
            },
            {
                "localStoreId": "ERP_S2",
                "erpStoreId": 2,
                "platform": "Shopify",
                "store_name": "shop-two",
                "site": "美国",
            },
        ],
    }


def test_explicit_two_shop_profile_does_not_become_global_authority():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import authorize_profile

    wire = {
        "actorId": "DEMO_A",
        "tenantId": "DEMO_TA",
        "environment": "sandbox",
        "storeIds": ["ERP_S1", "ERP_S2"],
    }
    me = {"id": 7, "role": "administrator", "permissions": ["*"]}
    shops = [
        {"id": 1, "tenant_id": 1, "platform": "Amazon", "store_name": "shop-one", "site": "美国"},
        {"id": 2, "tenant_id": 1, "platform": "Shopify", "store_name": "shop-two", "site": "美国"},
    ]
    assert authorize_profile(profile(), wire, me, shops, "ERP_S2")["erpStoreId"] == 2
    with pytest.raises(HubError):
        authorize_profile(profile(), wire, me, shops, "ERP_S3")
    me["id"] = 8
    with pytest.raises(HubError):
        authorize_profile(profile(), wire, me, shops, "ERP_S1")


def test_mapper_drops_other_shop_and_personal_text():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import (
        project_orders,
        project_voices,
    )

    rows = [
        {
            "id": 1,
            "tenant_id": 1,
            "store_name": "shop-one",
            "item_list": [{"sku": "s1", "quantity": 2}],
            "buyer": "PRIVATE",
            "phone": "PRIVATE",
            "status_text": "待发货",
        },
        {"id": 2, "tenant_id": 1, "store_name": "shop-two", "item_list": [{"sku": "s2", "quantity": 3}]},
    ]
    mapped = project_orders(rows, {"erpStoreId": 1, "store_name": "shop-one"}, 1)
    assert len(mapped) == 1 and mapped[0]["quantity"] == "2"
    assert "PRIVATE" not in str(mapped)
    v = project_voices(
        [
            {"id": 1, "store_id": 1, "body": "衣服破损 private@email.example", "sku": "s1"},
            {"id": 2, "store_id": 2, "body": "other store"},
        ],
        1,
        "2026-09-30T00:00:00Z",
    )
    assert len(v) == 1 and v[0]["category"] == "QUALITY"
    assert "private@" not in str(v) and "body" not in v[0]


def test_stock_without_source_store_is_not_assigned_to_current_shop():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_inventory

    rows = [
        {"id": 1, "tenant_id": 1, "store_id": 1, "sku": "s1", "wid": 3, "quantity": 5, "available": 4},
        {"id": 2, "tenant_id": 1, "sku": "s1", "wid": 3, "quantity": 20, "available": 20},
        {"id": 3, "tenant_id": 1, "store_id": 2, "sku": "s1", "wid": 3, "quantity": 10, "available": 10},
    ]
    value = project_inventory(rows, 1, 1, "2026-09-30T00:00:00Z")
    assert len(value) == 1 and value[0]["stock"] == "5"
    assert "reserved" not in value[0]


def test_customer_event_time_is_not_replaced_by_capture_time():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_voices

    rows = [{"id": 1, "store_id": 1, "created_at": "2026-09-01 00:00:00", "sku": "s1", "body": "damaged"}]
    value = project_voices(rows, 1, "2026-11-13T00:00:00Z")
    assert value[0].get("occurredAt") is None
    rows[0]["created_at"] = "2026-09-01T00:00:00+08:00"
    value = project_voices(rows, 1, "2026-11-13T00:00:00Z")
    assert value[0]["occurredAt"] == "2026-08-31T16:00:00Z"


def test_business_and_local_operational_times_use_different_zones():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import time_for

    p = {"businessTimezone": "Asia/Shanghai", "localTimezones": {"overseas": "America/New_York"}}
    assert time_for("2026-11-13 09:00:00", p, "overseas", "business") == "2026-11-13T01:00:00Z"
    assert time_for("2026-11-13 09:00:00", p, "overseas", "warehouse") == "2026-11-13T14:00:00Z"
    assert time_for("2026-11-13 09:00:00", p, "unknown", "warehouse") is None


def test_shared_supply_requires_both_authorized_stores_and_keeps_shared_label():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import (
        shared_supply_allowed,
        project_shared_supply,
    )

    p = profile()
    p["businessTimezone"] = "Asia/Shanghai"
    p["localTimezones"] = {"国内仓": "Asia/Shanghai"}
    wire = {
        "actorId": "DEMO_A",
        "tenantId": "DEMO_TA",
        "environment": "sandbox",
        "storeIds": ["ERP_S1", "ERP_S2"],
    }
    shops = [{"id": 1, "tenant_id": 1}, {"id": 2, "tenant_id": 1}]
    assert shared_supply_allowed(p, wire, shops)
    wire["storeIds"] = ["ERP_S1"]
    assert not shared_supply_allowed(p, wire, shops)
    groups = project_shared_supply(
        [
            {
                "id": 7,
                "tenant_id": 1,
                "order_sn": "PO7",
                "warehouse_name": "国内仓",
                "status_text": "待到货",
                "pending_qty": 4,
                "received_qty": 6,
                "planned_arrival": "2026-09-30 09:00:00",
                "item_list": [{"sku": "s1", "quantity": 10}],
            }
        ],
        [
            {
                "id": 9,
                "tenant_id": 1,
                "purchase_order_sn": "PO7",
                "warehouse_name": "国内仓",
                "status_text": "已入库",
                "create_time": "2026-09-29 09:00:00",
                "quantity": 6,
                "inspected_qty": 5,
                "available_qty": 4,
                "defective_qty": 1,
                "item_list": [{"sku": "s1", "quantity": 6, "defective_qty": 1}],
            }
        ],
        p,
    )
    assert groups["purchaseOrders"]["scopeLevel"] == "TENANT_SHARED"
    assert groups["purchaseOrders"]["coverage"] == "PARTIAL"
    assert groups["purchaseOrders"]["records"][0]["orderedQty"] == "10"
    receipt = groups["receipts"]["records"][0]
    assert receipt["receivedQty"] == "6" and receipt["pendingInspectionQty"] == "1"
    assert receipt["purchaseId"] == groups["purchaseOrders"]["records"][0]["id"]


def test_unlinked_receipt_keeps_quality_evidence_without_inventing_purchase():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_shared_supply

    p = profile()
    p["localTimezones"] = {"国内仓": "Asia/Shanghai"}
    groups = project_shared_supply(
        [],
        [
            {
                "id": 9,
                "tenant_id": 1,
                "purchase_order_sn": "OLD-PO",
                "warehouse_name": "国内仓",
                "status_text": "已入库",
                "create_time": "2026-09-29 09:00:00",
                "quantity": 6,
                "inspected_qty": 5,
                "available_qty": 4,
                "defective_qty": 1,
                "item_list": [{"sku": "s1", "quantity": 6, "defective_qty": 1}],
            }
        ],
        p,
    )
    assert groups["purchaseOrders"]["records"] == []
    assert len(groups["receipts"]["records"]) == 1
    assert len(groups["qualityInspections"]["records"]) == 1
    assert "UNLINKED_RECEIPT_LINES=1" in groups["receipts"]["reason"]


def test_unlinked_quality_voice_preserves_review_signal_without_claiming_rate():
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_voices
    from commerce_hub.modules.domain.operations.service import analyze_service

    rows = project_voices(
        [{"id": 1, "store_id": 1, "sku": "s1", "body": "破损", "created_at": "2026-09-29T01:00:00Z"}],
        1,
        "2026-11-13T00:00:00Z",
    )
    value = analyze_service(
        {"resources": {"voices": {"status": "AVAILABLE", "coverage": "COMPLETE", "records": rows}}},
        "2026-11-13T00:00:00Z",
    )
    assert any(x["code"] == "REVIEW_REPLENISHMENT_QUALITY" for x in value["suggestions"])
    assert value["gaps"]
    assert not any(
        m["code"].startswith("quality_complaint_rate") and m["value"] is not None for m in value["metrics"]
    )
