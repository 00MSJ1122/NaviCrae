import asyncio
import pytest
from commerce_hub.foundation.errors import HubError


def ops_profile():
    return {'approvedBy': 'USER_2026-11-13', 'actorId': 'A', 'tenantId': 'T', 'environment': 'sandbox', 'sourceActorId': 7, 'sourceTenantId': 1,
        'stores': [{'localStoreId': 'S', 'erpStoreId': 9, 'platform': 'amazon', 'store_name': 'store-a', 'site': 'US'}]}


def test_existing_operations_mapping_exact_order_only():
    from commerce_hub.modules.assistant.order_source import selected_profile, collect_status
    p = selected_profile(ops_profile(), {'actorId': 'A', 'tenantId': 'T', 'environment': 'sandbox', 'storeIds': ['S']}, 'S')
    seen = []
    class Source:
        async def me(self):
            return {'id': 7, 'role': 'administrator', 'permissions': ['*']}
        async def page(self, resource, query=None):
            seen.append(resource)
            if resource == 'store-authorizations':
                return [{'id': 9, 'tenant_id': 1, 'platform': 'amazon', 'store_name': 'store-a', 'site': 'US'}]
            assert query == {'field': 'order_sn', 'q': 'O-1', 'match': 'exact'}
            return [{'id': 1, 'order_sn': 'O-1'}]
        async def detail(self, resource, identifier):
            assert resource == 'sales-orders'
            return {'id': 1, 'tenant_id': 1, 'order_sn': 'O-1', 'store_id': 9, 'platform': 'amazon', 'store_name': 'store-a', 'site': 'US', 'payment_status': 'paid', 'fulfillment_status': 'shipped', 'buyer': 'SECRET'}
    data = asyncio.run(collect_status(Source(), p, {'actorId': 'A', 'tenantId': 'T', 'environment': 'sandbox', 'storeIds': ['S']}, 'O-1', 'Asia/Shanghai'))
    assert data['order']['payment_status'] == 'paid'
    assert 'SECRET' not in str(data)
    assert set(seen) == {'store-authorizations', 'sales-orders'}


def test_operations_mapping_cannot_grant_other_store():
    from commerce_hub.modules.assistant.order_source import selected_profile
    with pytest.raises(HubError):
        selected_profile(ops_profile(), {'actorId': 'A', 'tenantId': 'T', 'environment': 'sandbox', 'storeIds': ['OTHER']}, 'S')


def test_upstream_explicit_scope_revocation_not_admin_override():
    from commerce_hub.modules.assistant.order_source import selected_profile, authorize
    wire = {'actorId': 'A', 'tenantId': 'T', 'environment': 'sandbox', 'storeIds': ['S']}
    p = selected_profile(ops_profile(), wire, 'S')
    class Source:
        async def me(self):
            return {'id': 7, 'scope': {'shops': [], 'warehouses': []}, 'role': 'administrator', 'permissions': ['*']}
        async def page(self, *args):
            return [{'id': 9, 'tenant_id': 1, 'platform': 'amazon', 'store_name': 'store-a', 'site': 'US'}]
    with pytest.raises(HubError):
        asyncio.run(authorize(Source(), p, wire))
