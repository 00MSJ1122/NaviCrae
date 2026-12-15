from commerce_hub.modules.integrations.erp_connection import approved_profile, erp_system
"""Bounded status-only ERP collection reusing approved source identity policies."""
from commerce_hub.foundation.clock import iso, utcnow, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.teaching_erp.mapping import check_mapping, check_shop
from commerce_hub.modules.integrations.adapters.teaching_erp.mapper import safe, ORDER
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import authorize_profile


def selected_profile(operations, wire, store_id):
    matches = [s for s in operations.get('stores', []) if s.get('localStoreId') == store_id]
    if (len(matches) != 1 or store_id not in wire['storeIds'] or operations.get('actorId') != wire['actorId']
            or operations.get('tenantId') != wire['tenantId'] or operations.get('environment') != wire['environment']
            or not approved_profile(operations)):
        raise HubError('ERP_MAPPING_DENIED', 403)
    source = matches[0]
    return {'profileId': 'assistant-approved-operations', 'mappingVersion': operations.get('mappingVersion', 'assistant-status-1'),
            'localActorId': wire['actorId'], 'localTenantId': wire['tenantId'], 'environment': wire['environment'],
            'localStoreId': store_id, 'erpActorId': operations['sourceActorId'], 'erpTenantId': operations['sourceTenantId'],
            'erpStoreId': source['erpStoreId'], 'platform': source['platform'], 'store_name': source['store_name'],
            'site': source['site'], 'published': True, 'operationsProfile': operations}


async def authorize(client, profile, wire):
    me = await client.me()
    shops = await client.page('store-authorizations')
    if 'operationsProfile' in profile:
        authorize_profile(profile['operationsProfile'], wire, me, shops, profile['localStoreId'])
    else:
        check_mapping(profile, wire, me)
        rows = [s for s in shops if s.get('id') == profile['erpStoreId']]
        if len(rows) != 1:
            raise HubError('ERP_MAPPING_DENIED', 403)
        check_shop(profile, rows[0])
    return digest(profile)


async def collect_status(client, profile, wire, order_number, source_timezone):
    if not isinstance(order_number, str) or not order_number.strip() or len(order_number) > 128:
        raise HubError('ERP_ORDER_REFERENCE_REQUIRED', 400)
    started = iso(utcnow())
    mapping_hash = await authorize(client, profile, wire)
    rows = await client.page('sales-orders', {'field': 'order_sn', 'q': order_number, 'match': 'exact'})
    if len(rows) != 1 or rows[0].get('order_sn') != order_number:
        raise HubError('ERP_EXACT_MATCH_FAILED', 409)
    identifier = rows[0].get('id')
    if type(identifier) is not int or identifier <= 0:
        raise HubError('ERP_EXACT_MATCH_FAILED', 409)
    order = await client.detail('sales-orders', identifier)
    def projection(row):
        if row.get('id') != identifier or row.get('order_sn') != order_number:
            raise HubError('ERP_EXACT_MATCH_FAILED', 409)
        if (row.get('tenant_id') != profile['erpTenantId']
                or any(row.get(k) != profile[k] for k in ('platform', 'store_name', 'site'))
                or row.get('store_id') is not None and row['store_id'] != profile['erpStoreId']):
            raise HubError('ERP_MAPPING_DENIED', 403)
        return safe(row, ORDER, source_timezone)
    projected = projection(order)
    end = projection(await client.detail('sales-orders', identifier))
    if end != projected:
        raise HubError('ERP_SOURCE_CHANGED', 409)
    if await authorize(client, profile, wire) != mapping_hash:
        raise HubError('ERP_MAPPING_CHANGED', 403)
    completed = iso(utcnow())
    value = {'kind': 'ERP_ORDER_STATUS', 'orderId': order_number, 'storeId': profile['localStoreId'],
        'order': projected, 'deliveredAt': None, 'requiredFieldsMissing': [],
        'captureStartedAt': started, 'captureCompletedAt': completed,
        'sourceUpdatedAt': projected.get('updated_at'),
        'erpProfile': {'profileId': profile['profileId'], 'mappingVersion': profile['mappingVersion'], 'profileHash': mapping_hash},
        'sourceSystem': erp_system(getattr(client, "settings", None)), 'sourceId': erp_system(getattr(client, "settings", None))+':sales-orders:' + str(identifier),
        'captureConsistency': 'BOUNDED_OBSERVATION_NOT_UPSTREAM_ATOMIC'}
    value['erpProjectionHash'] = digest(projected)
    return value
