import pytest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.teaching_erp.mapping import check_mapping
from commerce_hub.modules.integrations.adapters.teaching_erp.mapper import project_bundle


def profile():
    return dict(
        profileId="test",
        mappingVersion="v1",
        localActorId="DEMO_A",
        localStoreId="SA",
        localTenantId="DEMO_TA",
        environment="sandbox",
        erpActorId=7,
        erpTenantId=1,
        erpStoreId=9,
        platform="amazon",
        store_name="store-a",
        site="US",
        published=True,
    )


def scope():
    return dict(actorId="DEMO_A", tenantId="DEMO_TA", environment="sandbox", storeIds=["SA"])


def order():
    return dict(
        id=1,
        tenant_id=1,
        order_sn="ORD-1",
        platform="amazon",
        store_name="store-a",
        site="US",
        item_list=[dict(sku="SKU1", quantity=1, unit_price=999)],
        buyer="SECRET",
        phone="SECRET",
        shipping_address="SECRET",
        amount=999,
        updated_at="2026-11-12T00:00:00Z",
    )


def test_mapping_never_inherits_privileged_source_scope():
    p = profile()
    me = dict(id=7, scope=None)
    check_mapping(p, scope(), me)
    with pytest.raises(HubError, match="ERP_SCOPE_UNKNOWN"):
        check_mapping(p, scope(), dict(id=7))
    with pytest.raises(HubError, match="ERP_SOURCE_DENIED"):
        check_mapping(p, scope(), dict(id=7, scope=dict(shops=[], warehouses=[])))
    s = scope()
    s["actorId"] = "DEMO_B"
    with pytest.raises(HubError, match="ERP_MAPPING_DENIED"):
        check_mapping(p, s, me)


def test_safe_projection_exact_identity_missing_delivery():
    data = project_bundle(
        order(), [], [dict(id=5, order_id=1, received_at="2026-11-12T00:00:00Z")], profile(), "ORD-1"
    )
    assert data["deliveredAt"] is None and data["customerItemCondition"] == "UNKNOWN"
    assert "deliveredAt" in data["requiredFieldsMissing"]
    assert "SECRET" not in str(data) and "unit_price" not in str(data)
    o = order()
    o["order_sn"] = "ORD-10"
    with pytest.raises(HubError, match="ERP_EXACT_MATCH_FAILED"):
        project_bundle(o, [], [], profile(), "ORD-1")
    with pytest.raises(HubError, match="ERP_RETURN_ORDER_MISMATCH"):
        project_bundle(order(), [], [dict(id=5, order_id=2)], profile(), "ORD-1")
