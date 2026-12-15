import asyncio
from datetime import timedelta

import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.contracts.assistant import AssistantSlots
from commerce_hub.foundation.clock import utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor
from tests.integration.test_erp_capture import FakeSource
from tests.integration.test_erp_mapping import profile


def order_tool(seeded, source=None):
    from commerce_hub.modules.assistant.orders import OrderStatusTool
    c = Container(seeded.settings.model_copy(update={'source_mode': 'erp-readonly'}), seeded.db, seeded.store)
    source = source or FakeSource()
    class Client:
        async def __aenter__(self):
            return source
        async def __aexit__(self, *args):
            pass
    return OrderStatusTool(c, profile_loader=profile, client_factory=lambda: Client()), c, source


def test_status_without_delivered_at(seeded):
    class StatusSource(FakeSource):
        async def detail(self, resource, identifier):
            data = await super().detail(resource, identifier)
            if resource == 'sales-orders':
                data.update(fulfillment_status='SHIPPED', payment_status='PAID')
            return data
    tool, _, source = order_tool(seeded, StatusSource())
    response = asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    assert response.status == 'ANSWERED'
    assert response.facts['paymentStatus'] == 'PAID'
    assert response.facts['fulfillmentStatus'] == 'SHIPPED'
    assert response.facts['trackingEvents'] is None
    assert response.verification == 'DETERMINISTIC'
    assert response.evidence and 'SECRET' not in str(response)
    assert response.usage['realProviderSends'] == 0
    assert response.evidence[0]['sourceLabel'] == 'ERP 业务数据'
    assert '尚非真实' not in ''.join(response.limitations)
    assert response.evidence[0]['sourceSystem'] == 'TEACHING_ERP_ORDER_STATUS'


def test_successful_evidence_and_same_key_replay(seeded):
    from tests.integration.test_api_reports import client_for
    tool, c, _ = order_tool(seeded)
    c.assistant.orders = tool
    client = client_for(c)
    headers = {'Idempotency-Key': 'order-success'}
    body = {'question': '订单号 ORD-1 到哪了？'}
    first = client.post('/assistant/ask', json=body, headers=headers)
    assert first.status_code == 200 and first.json()['status'] == 'ANSWERED'
    source = client.get(first.json()['evidence'][0]['url'])
    assert source.status_code == 200 and source.json()['order']['order_sn'] == 'ORD-1'
    replay = client.post('/assistant/ask', json=body, headers=headers)
    assert replay.status_code == 200
    assert replay.json()['requestId'] == first.json()['requestId']
    assert replay.json()['facts'] == first.json()['facts']


def test_exact_order_and_store_check(seeded):
    tool, _, source = order_tool(seeded)
    with pytest.raises(HubError):
        asyncio.run(tool.query(seeded.scope, 'ORD-10', 'SA'))
    with pytest.raises(HubError) as caught:
        asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SX'))
    assert caught.value.status == 403


def test_status_cache_does_not_replace_legacy_cx_order_bundle(seeded):
    from sqlalchemy import select, func
    from commerce_hub.infrastructure.mysql import FactRecord
    tool, _, _ = order_tool(seeded)
    asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    with seeded.db.uow() as s:
        assert s.scalar(select(func.count()).select_from(FactRecord).where(FactRecord.source_system == 'TEACHING_ERP', FactRecord.kind == 'ORDER')) == 0
        assert s.scalar(select(func.count()).select_from(FactRecord).where(FactRecord.source_system == 'TEACHING_ERP_ORDER_STATUS', FactRecord.kind == 'ORDER_STATUS')) == 1


def test_temporary_failure_can_use_authorized_cache(seeded):
    tool, _, source = order_tool(seeded)
    asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    async def temporary(resource, identifier):
        raise HubError('ERP_TRANSPORT_UNAVAILABLE', 409)
    source.detail = temporary
    response = asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    assert response.facts['stale'] is True
    assert response.facts['cacheAgeSeconds'] >= 0
    assert response.captured_at


def test_access_denied_never_falls_back(seeded):
    tool, _, source = order_tool(seeded)
    asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    async def denied():
        raise HubError('ERP_SOURCE_DENIED', 403)
    source.me = denied
    with pytest.raises(HubError, match='ERP_SOURCE_DENIED'):
        asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))


def test_not_found_never_falls_back(seeded):
    tool, _, source = order_tool(seeded)
    asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    old = source.page
    async def empty(resource, query=None):
        return [] if resource == 'sales-orders' else await old(resource, query)
    source.page = empty
    with pytest.raises(HubError, match='ERP_EXACT_MATCH_FAILED'):
        asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))


def test_revoked_actor_cannot_read_old_evidence(seeded):
    tool, _, _ = order_tool(seeded)
    response = asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).auth_epoch += 1
    with pytest.raises(HubError, match='ACCESS_REVOKED'):
        asyncio.run(tool.evidence(seeded.scope, response.evidence[0]['id']))


def test_cache_age_is_bounded(seeded):
    from sqlalchemy import select
    from commerce_hub.infrastructure.mysql import FactRecord
    tool, _, source = order_tool(seeded)
    asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))
    with seeded.db.uow() as s:
        row = s.scalar(select(FactRecord).where(FactRecord.source_system == 'TEACHING_ERP_ORDER_STATUS'))
        row.observed_at = utcnow() - timedelta(hours=2)
    async def temporary(resource, identifier):
        raise HubError('ERP_TRANSPORT_UNAVAILABLE', 409)
    source.detail = temporary
    with pytest.raises(HubError, match='ERP_TRANSPORT_UNAVAILABLE'):
        asyncio.run(tool.query(seeded.scope, 'ORD-1', 'SA'))


def inventory_tool(seeded):
    from commerce_hub.modules.assistant.inventory import InventoryTool
    c = Container(seeded.settings, seeded.db, seeded.store)
    return InventoryTool(c), c


def test_inventory_numbers_match_existing_query(seeded):
    from commerce_hub.modules.integrations.inventory import load_bundles, combine_bundles
    from commerce_hub.modules.domain.inventory.query import query_inventory
    from commerce_hub.contracts.inventory import InventoryQuery
    tool, c = inventory_tool(seeded)
    slots = AssistantSlots(sku='TEE-R-M', store_id='SA', date_from='2026-11-01', date_to='2026-11-10')
    response = asyncio.run(tool.query(seeded.scope, slots))
    values, _ = load_bundles(c, seeded.scope, ['SA'], slots.date_from, slots.date_to)
    expected = query_inventory(combine_bundles(values), InventoryQuery(skus=['TEE-R-M'], storeIds=['SA'], dateFrom=slots.date_from, dateTo=slots.date_to).model_dump())
    assert response.status == 'ANSWERED'
    assert response.facts['rows'] == expected['rows']
    assert response.as_of == values[0]['stockObservedAt']
    assert response.usage['realProviderSends'] == 0


def test_erp_inventory_business_label_preserves_raw_provenance(seeded, monkeypatch):
    import copy
    import commerce_hub.modules.assistant.inventory as adapter
    from commerce_hub.modules.integrations.inventory import load_bundles
    tool, c = inventory_tool(seeded)
    values, refs = load_bundles(c, seeded.scope, ['SA'], '2026-11-01', '2026-11-10')
    values = copy.deepcopy(values)
    values[0].update(sourceMode='erp-readonly', datasetKind='SYNTHETIC_TEACHING')
    monkeypatch.setattr(adapter, 'load_bundles', lambda *args: (values, refs))
    response = asyncio.run(tool.query(seeded.scope, AssistantSlots(sku='TEE-R-M', store_id='SA',
        date_from='2026-11-01', date_to='2026-11-10')))
    assert response.status == 'ANSWERED'
    assert '来源：ERP 业务数据' in response.limitations
    assert response.facts['source']['datasetKind'] == 'SYNTHETIC_TEACHING'
    assert 'SYNTHETIC_TEACHING' not in ''.join(response.limitations)


def test_missing_inventory_not_zero(seeded):
    tool, _ = inventory_tool(seeded)
    response = asyncio.run(tool.query(seeded.scope, AssistantSlots(sku='NO-SUCH-SKU', store_id='SA', date_from='2026-11-01', date_to='2026-11-10')))
    assert response.status == 'NO_EVIDENCE'
    assert response.facts.get('rows') == []
    assert '0 件' not in (response.answer or '')


def test_unknown_inventory_fields_remain_unknown(seeded):
    tool, _ = inventory_tool(seeded)
    response = asyncio.run(tool.query(seeded.scope, AssistantSlots(sku='TEE-R-L', store_id='SA', date_from='2026-11-01', date_to='2026-11-10')))
    assert any(r['metrics']['frozen']['value'] is None for r in response.facts['rows'])


def test_inventory_requires_explicit_sku_and_period(seeded):
    tool, _ = inventory_tool(seeded)
    response = asyncio.run(tool.query(seeded.scope, AssistantSlots(store_id='SA')))
    assert response.status == 'NO_EVIDENCE'
    assert response.facts == {}


def test_assistant_inventory_route_reuses_tool_without_models(seeded):
    from tests.integration.test_api_reports import client_for
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    response = client.post('/assistant/ask', json={'question': 'SKU TEE-R-M 库存，2026-11-01 至 2026-11-10'}, headers={'Idempotency-Key': 'inventory-tool'})
    assert response.status_code == 200
    assert response.json()['status'] == 'ANSWERED'
    assert response.json()['verification'] == 'DETERMINISTIC'
    assert response.json()['usage']['realProviderSends'] == 0
    assert response.json()['facts']['rows']


def test_missing_tool_slots_use_only_one_clarification(seeded):
    from tests.integration.test_api_reports import client_for
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = client.post('/assistant/ask', json={'question': '库存多少'}, headers={'Idempotency-Key': 'missing-slots'}).json()
    assert first['status'] == 'NEEDS_INPUT'
    second = client.post('/assistant/ask', json={'question': '库存多少', 'continuationToken': first['clarification']['continuationToken'], 'clarificationAnswer': 'SKU TEE-R-M，2026-11-01 至 2026-11-10'}, headers={'Idempotency-Key': 'filled-slots'}).json()
    assert second['status'] == 'ANSWERED'
    assert second['clarification'] is None
    assert second['facts']['rows']


def test_relative_period_is_shanghai_calendar():
    from commerce_hub.modules.assistant.inventory import resolve_period
    assert resolve_period('上个月', now='2026-11-01T00:30:00+08:00') == ('2026-10-01', '2026-10-31')
    assert resolve_period('昨天', now='2026-10-31T17:00:00Z') == ('2026-10-31', '2026-10-31')
    assert resolve_period('2026-11-01 至 2026-11-10') == ('2026-11-01', '2026-11-10')
    assert resolve_period('随便看看') is None
