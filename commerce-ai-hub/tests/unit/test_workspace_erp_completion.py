import asyncio
from decimal import Decimal
from types import SimpleNamespace
import pytest
from commerce_hub.modules.domain.metrics.replenishment import project_daily
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import project_orders
from commerce_hub.modules.integrations.adapters.teaching_erp.workspace_fields import collect_workspace_fields, package_id


def test_daily_piece_forecast_uses_cumulative_rounding_without_amplifying_daily_rate():
    rows = project_daily(available=2, daily_demand=Decimal('0.1333333333333333333333333333'), horizon_days=30)
    assert sum(r.demand for r in rows) == 4
    assert rows[-1].balance == -2
    assert {r.demand for r in rows} == {0, 1}
    assert all(r.balance == r.balance.to_integral_value() for r in rows)


def test_order_promises_and_allocations_require_explicit_values_and_are_per_line():
    shop = {'erpStoreId': 5, 'store_name': 'A'}
    row = {'id': 1, 'tenant_id': 1, 'store_id': 5, 'allocated_qty': 9,
           'promised_ship_at': '2026-11-01T08:00:00Z', 'promised_delivery_at': '2026-11-07T08:00:00Z',
           'item_list': [{'sku': 'S', 'quantity': 2, 'allocated_qty': 1}, {'sku': 'T', 'quantity': 4}]}
    rows = project_orders([row], shop, 1)
    assert rows[0]['allocatedQty'] == '1' and 'allocatedQty' not in rows[1]
    assert rows[0]['promisedDeliveryAt'] == '2026-11-07T08:00:00Z'
    assert project_orders([{**row, 'store_id': 6}], shop, 1) == []


def test_native_customer_events_link_exact_package_and_exclude_other_shop():
    order = {'id': 1, 'tenant_id': 1, 'store_id': 5, 'item_list': [{'sku': 'S', 'quantity': 2}],
        'shipments': [{'outbound_id': 8, 'reference': 'R', 'items': [{'sku': 'S', 'quantity': 2}], 'shipped_at': '2026-11-01T00:00:00Z'}]}
    events = [{'id': 1, 'store_id': 5, 'order_id': 1, 'outbound_id': 8, 'sku': 'S', 'reference': 'R',
               'quantity': 2, 'status': 'DELIVERED', 'occurred_at': '2026-11-04T00:00:00Z'}]
    class Client:
        async def bounded_rows(self, resource, query):
            assert query.get('store_id') == 5
            return {'outbound-orders': [{'id': 8, 'tenant_id': 1, 'store_id': 5, 'warehouse_name': 'W',
                'item_list': [{'sku': 'S', 'quantity': 2}], 'status_text': '已出库'}], 'delivery-events': events}.get(resource, []), True
    result = asyncio.run(collect_workspace_fields(Client(), {'sourceTenantId': 1}, {'erpStoreId': 5, 'store_name': 'A'}, [order], [], {}))
    pid = package_id(1, 8, 'R', 'S')
    assert result['packages']['coverage'] == 'COMPLETE'
    assert result['trackingEvents']['records'][0]['packageId'] == pid
    assert result['outbounds']['records'][0]['quantity'] == '2'
    assert result['outbounds']['records'][0]['occurredAt'] == '2026-11-01T00:00:00Z'
    events[0]['outbound_id'] = 99
    bad = asyncio.run(collect_workspace_fields(Client(), {'sourceTenantId': 1}, {'erpStoreId': 5, 'store_name': 'A'}, [order], [], {}))
    assert bad['trackingEvents']['coverage'] == 'PARTIAL' and bad['trackingEvents']['records'] == []


@pytest.mark.parametrize('status', ['UNALLOCATED', 'unallocated', ' Unallocated '])
def test_zero_unallocated_balance_is_not_a_missing_timestamp_event(status):
    from commerce_hub.modules.domain.operations.fulfillment import analyze_fulfillment
    order = {'id': 1, 'tenant_id': 1, 'store_id': 5, 'status': 'OPEN',
             'promised_ship_at': '2026-11-18T00:00:00Z', 'promised_delivery_at': '2026-11-21T00:00:00Z',
             'item_list': [{'sku': 'S', 'quantity': 2, 'allocated_qty': 0}]}
    allocation = {'id': 9, 'store_id': 5, 'order_id': 1, 'sku': 'S', 'warehouse_id': 10,
                  'quantity': '0.00', 'status': status, 'allocated_at': None}
    class Client:
        async def bounded_rows(self, resource, query):
            return ([allocation] if resource == 'order-allocations' else []), True
    def analyze():
        groups = asyncio.run(collect_workspace_fields(Client(), {'sourceTenantId': 1},
            {'erpStoreId': 5, 'store_name': 'A'}, [order], [], {}))
        groups['orders'] = {'status': 'AVAILABLE', 'coverage': 'COMPLETE', 'records':
            project_orders([order], {'erpStoreId': 5, 'store_name': 'A'}, 1)}
        return groups['allocations']['records'][0], analyze_fulfillment({'resources': groups}, '2026-11-17T00:00:00Z')
    row, report = analyze()
    assert 'occurredAt' not in row
    assert not any(g['resource'] == 'allocations' and 'occurredAt' in g['reason'] for g in report['gaps'])
    allocation.update(quantity=1, status='ALLOCATED')
    row, report = analyze()
    assert row['occurredAt'] is None
    assert any(g['resource'] == 'allocations' and 'occurredAt' in g['reason'] for g in report['gaps'])
    allocation['allocated_at'] = '2026-11-16T00:00:00Z'
    row, report = analyze()
    assert row['occurredAt'] == allocation['allocated_at']
    assert not any(g['resource'] == 'allocations' and 'occurredAt' in g['reason'] for g in report['gaps'])
