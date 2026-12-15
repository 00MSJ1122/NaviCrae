import asyncio
import copy
from types import SimpleNamespace
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.teaching_erp.forms import FormClient, FormGateway, canonical_snapshot
from commerce_hub.modules.execution.application.business_forms import create_body, equal


def test_write_client_denies_unapproved_routes_and_never_retries_a_lost_reply():
    writes = []
    def handler(request):
        writes.append((request.method, request.url.path))
        raise httpx.ReadTimeout('lost reply', request=request)
    async def run():
        async with FormClient(Settings(business_forms_erp_write_enabled=True), httpx.MockTransport(handler)) as client:
            client.access_token = 'synthetic-test-token'
            with pytest.raises(HubError, match='ERP_ENDPOINT_DENIED'):
                await client.write('POST', '/api/v1/stock/inbound-orders/confirm', {'ids':[7]})
            with pytest.raises(HubError, match='ERP_RESULT_UNCERTAIN'):
                await client.write('POST', '/api/v1/inbound-orders', {'order_sn':'BF-test'})
        assert len(writes) == 1
        async with FormClient(Settings(business_forms_erp_write_enabled=False), httpx.MockTransport(handler)) as client:
            with pytest.raises(HubError, match='ERP_WRITE_DISABLED'):
                await client.write('POST', '/api/v1/inbound-orders', {})
        assert len(writes) == 1
    asyncio.run(run())


def test_write_client_preserves_batch_partial_failure_for_executor():
    async def run():
        async with FormClient(Settings(business_forms_erp_write_enabled=True), httpx.MockTransport(
            lambda r: httpx.Response(200, json={'code':0,'data':{'success':0,'fail':1,'failList':[{'id':8}]}})
        )) as client:
            client.access_token = 'synthetic-test-token'
            result = await client.write('POST', '/api/v1/stock/outbound-orders/confirm', {'ids':[8]})
            assert result['fail'] == 1
    asyncio.run(run())


def test_short_nonfinal_and_repeated_pages_are_rejected():
    erp = object.__new__(FormGateway)
    async def get(path, query):
        return {'items':[{'id':i+1} for i in range(80)],'total':105,'limit':100,'offset':query['offset']}
    erp.client = SimpleNamespace(_get=get)
    with pytest.raises(HubError, match='ERP_PAGE_INCOMPLETE'):
        asyncio.run(erp.rows('inventory'))


def test_snapshot_compares_numbers_and_dates_without_inventing_missing_values():
    snapshot = {'warehouse_id':2,'warehouse_name':'仓库甲','rows':[{'id':11,'sku':'0012','batch_no':'B1',
        'quantity': '10', 'available':'10','defective':'0','unavailable_other':'0',
        'revision':1,'ledger_version':3,'updated_at':'2026-11-14 00:00:00'}]}
    normalized = canonical_snapshot(snapshot)
    assert normalized['rows'][0]['defective'] == 0
    assert normalized['rows'][0]['updated_at'] == '2026-11-14T00:00:00'
    del snapshot['rows'][0]['defective']
    with pytest.raises(HubError, match='FORM_COUNT_SNAPSHOT_INCOMPLETE'):
        canonical_snapshot(snapshot)


def test_source_rejects_third_store_on_nested_line_before_returning_data():
    erp = object.__new__(FormGateway)
    erp.profile = {'sourceTenantId':1,'stores':[{'erpStoreId':1,'store_name':'店铺甲'}]}
    erp.shared = True
    async def get(path):
        return {'id':7,'tenant_id':1,'item_list':[{'sku':'0012','quantity':12,'store_id':3}]}
    erp.client = SimpleNamespace(_get=get)
    with pytest.raises(HubError, match='FORM_SOURCE_DENIED'):
        asyncio.run(erp.source('inbound-orders', 7))


def test_received_inbound_uses_exact_erp_relationship_and_reads_back_document():
    erp = object.__new__(FormGateway)
    calls = []
    async def source(resource, identifier):
        calls.append((resource, identifier))
        return {'id':identifier,'order_sn':'IB-DEL-7'}
    async def get(path):
        assert path == '/api/v1/record-context/supplier-deliveries/7'
        return {'record':{'id':7},'related':[{'resource':'inbound-orders','id':901,'relationship':'收货生成入库'}]}
    erp.client = SimpleNamespace(_get=get)
    erp.source = source
    result = asyncio.run(erp.received_inbound(7))
    assert result['id'] == 901 and calls == [('supplier-deliveries',7),('inbound-orders',901)]


def test_create_body_matches_erp_allowlist_and_does_not_default_unknown_money():
    values = {'receipt_no':'RECEIPT-1','warehouse_name':'仓库甲','type':0,'purchase_order_sn':'PO7',
        'supplier_name':'供应商甲','freight':None,'other_fee':None,'purchase_unit_price':None,
        'item_list':[{'sku':'0012','quantity':12}]}
    body = create_body('INBOUND_ORDER', values, {}, 'key')
    assert body['type'] == 0 and body['freight'] is None and 'receipt_no' not in body
    assert set(body) <= {'order_sn','type','warehouse_name','purchase_order_sn','supplier_name','tracking_no',
                         'purchase_unit_price','freight','other_fee','remark','item_list','quantity'}


def test_readback_ignores_line_order_but_never_duplicate_or_missing_line():
    expected = [{'sku':'A','quantity':12},{'sku':'B','quantity':0}]
    assert equal([{'sku':'B','quantity':'0'},{'sku':'A','quantity':'12'}], expected)
    assert not equal([{'sku':'A','quantity':12},{'sku':'A','quantity':0}], expected)
    assert not equal([{'sku':'A','quantity':12},{'sku':'B','quantity':None}], expected)


def test_stock_count_requires_every_frozen_batch_and_actual_values():
    from commerce_hub.foundation.clock import digest
    erp = object.__new__(FormGateway)
    erp.mapping_hash = 'mapping'
    snapshot = {'rows':[{'id':11},{'id':12}]}
    async def authorize():
        pass
    async def warehouses():
        return []
    async def inventory_snapshot(identifier):
        return copy.deepcopy(snapshot)
    erp.authorize, erp.warehouses, erp.inventory_snapshot = authorize, warehouses, inventory_snapshot
    with pytest.raises(HubError, match='FORM_COUNT_ALL_BATCHES_REQUIRED'):
        asyncio.run(erp.preflight('STOCK_COUNT', {'warehouse_id':2,'item_list':[{'inventory_id':11,'good':0,'defective':0}]},
            {'mappingHash':'mapping','inventoryHash':digest(snapshot)}))
