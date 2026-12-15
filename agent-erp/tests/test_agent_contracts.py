"""Real Agent clients against an isolated ERP; never writes live business databases."""
import asyncio
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import httpx
from pydantic import SecretStr
from fastapi import FastAPI
from erp.database import environment
from test_erp import client, create, seed

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'commerce-ai-hub/src'))
from commerce_hub.modules.integrations.adapters.teaching_erp.inventory import InventoryClient, collect_inventory
from commerce_hub.modules.integrations.adapters.teaching_erp.forms import FormClient, FormGateway, canonical_snapshot
from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient
from commerce_hub.modules.assistant.order_source import collect_status, selected_profile
from commerce_hub.bootstrap.replenishment_settings import Settings as ErpSettings
from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient as WriteClient
from commerce_hub.modules.execution.adapters.actions.erp import PurchasePlan, ErpActionAdapter
from commerce_hub.modules.execution.application.business_forms import BusinessFormExecutions, create_body
from commerce_hub.foundation.clock import digest


def connection(client):
    cfg = environment()
    app = FastAPI()
    app.mount('/lingxing-erp', client.app)
    transport = httpx.ASGITransport(app=app)
    settings = SimpleNamespace(erp_connection_id=cfg['ERP_CONNECTION_ID'], erp_base_url='http://127.0.0.1:8020/lingxing-erp',
        erp_username=SecretStr(cfg['ERP_ADMIN_USER']), erp_password=SecretStr(cfg['ERP_ADMIN_PASSWORD']),
        erp_ca_file='', business_forms_erp_write_enabled=True)
    return transport, settings


def profile(store):
    cfg=environment()
    return {'approvedBy':'USER_2026-11-15','actorId':'DEMO_A','tenantId':'DEMO_TA','environment':'sandbox',
        'sourceActorId':1,'sourceTenantId':1,'connectionId':cfg['ERP_CONNECTION_ID'], 'mappingVersion':'own-test',
        'stores':[{'localStoreId':'ERP_S1','erpStoreId':store['id'], **{k:store[k] for k in ['store_name','platform','site']}}],
        'localTimezones':{'TEST WAREHOUSE':'UTC'}, 'businessTimezone':'UTC',
        'tenantSharedSupply':{'approvedBy':'USER_2026-11-15','sourceTenantId':1,'contributorStoreIds':['ERP_S1']}}


WIRE={'actorId':'DEMO_A','tenantId':'DEMO_TA','environment':'sandbox','storeIds':['ERP_S1'],'authorizationEpoch':1}


def test_real_inventory_client_unknowns_and_explicit_owner_facts(client):
    store,wh,supplier,person,product=seed(client)
    create(client,'inventory',{'sku':product['sku'],'wid':wh['id'],'warehouse_name':wh['name'], 'store_id':store['id'],
        'quantity':5,'available':5,'reserved':0,'frozen':0,'defective':0,'unavailable_other':0,'bucket_semantics':'DISJOINT'})
    transport,settings=connection(client)
    async def capture():
        async with InventoryClient(settings,transport=transport) as remote:
            return (await collect_inventory(remote,profile(store),WIRE,['ERP_S1'],'2026-11-01','2026-11-15'))[0]
    bundle=asyncio.run(capture())
    assert bundle['datasetKind']=='USER_MAINTAINED'
    stock=bundle['resources']['inventory']['records'][0]
    assert stock['stock']=='5' and stock['reserved']=='0' and stock['unsellable']=='0'
    sales=bundle['resources']['sales']
    assert sales['coverage']=='PARTIAL' and sales['records'][0]['soldQty'] is None
    create(client,'agent-facts',{'kind':'sales','sku':product['sku'],'store_id':store['id'],'warehouse_id':wh['id'],
        'period_start':'2026-11-01','period_end':'2026-11-15','sold_qty':0,'open_demand_qty':0,'proof':'manually verified test evidence'})
    bundle=asyncio.run(capture())
    assert bundle['resources']['sales']['records'][0]['soldQty']=='0'
    assert bundle['resources']['sales']['coverage']=='COMPLETE'


def test_real_purchase_adapter_create_submit_reconcile(client):
    store,wh,supplier,person,product=seed(client)
    transport,settings=connection(client)
    cfg=environment()
    async def purchase():
        options=ErpSettings(ERP_BASE_URL=settings.erp_base_url,ERP_CONNECTION_ID=settings.erp_connection_id,
            ERP_APP_ID=cfg['ERP_ADMIN_USER'],ERP_APP_SECRET=cfg['ERP_ADMIN_PASSWORD'],ERP_WRITE_ENABLED=True)
        async with httpx.AsyncClient(transport=transport) as http:
            remote=WriteClient(options,http=http)
            adapter=ErpActionAdapter(remote)
            plan=PurchasePlan(product['sku'],supplier['name'],wh['name'],Decimal(3),Decimal(2),person['username'],
                currency='CNY',planned_arrival='2026-12-01',tax_rate=0,freight=Decimal(0),other_fee=Decimal(0),
                store_id=store['id'],store_name=store['store_name'],warehouse_id=wh['id'])
            source=await adapter.create_plan(plan,'TEST-CONTRACT')
            plan=replace(plan,source_plan_no=source['planNo'])
            receipt=await adapter.create(plan,'TEST-CONTRACT')
            receipt=await adapter.submit(receipt)
            assert receipt.status=='待审核' and receipt.approval_no
            assert (await adapter.reconcile('TEST-CONTRACT',plan=plan))['state']=='SUBMITTED'
    asyncio.run(purchase())
    assert client.get('/api/v1/purchase-orders').json()['total']==1
    assert client.get('/api/v1/purchase-orders').json()['items'][0]['store_id']==store['id']


def test_form_client_count_snapshot(client):
    store,wh,supplier,person,product=seed(client)
    create(client,'inventory',{'sku':product['sku'],'wid':wh['id'],'warehouse_name':wh['name'], 'store_id':store['id'],
        'quantity':5,'available':5,'reserved':0,'frozen':0,'defective':0,'unavailable_other':0})
    transport,settings=connection(client)
    async def count():
        async with FormClient(settings,transport=transport) as remote:
            result=await remote.write('POST','/api/v1/stock-counts',{'count_no':'COUNT-CONTRACT','warehouse_id':wh['id'],'reason':'test actual snapshot'})
            snapshot=canonical_snapshot(result['snapshot'])
            assert snapshot['rows'][0]['quantity']==5
            assert snapshot['rows'][0]['revision']==1
            assert snapshot['rows'][0]['unavailable_other']==0
    asyncio.run(count())
    assert client.get('/api/v1/stock-counts?view=summary').json()['items'][0]['totals']['counted'] is None


def test_assistant_queries_only_own_erp_exact_order(client):
    store,wh,supplier,person,product=seed(client)
    create(client,'sales-orders',{'order_sn':'OWN-SALE','platform_order_sn':'OWN-PLATFORM','platform':store['platform'],
        'store_id':store['id'],'store_name':store['store_name'],'site':store['site'],'shipping_warehouse':wh['name'],
        'item_list':[{'sku':product['sku'],'quantity':2,'unit_price':3}],'amount':6,'currency':'CNY','order_time':'2026-11-15T08:00:00Z'})
    transport,settings=connection(client)
    async def query():
        async with ErpClient(settings,transport=transport) as remote:
            return await collect_status(remote,selected_profile(profile(store),WIRE,'ERP_S1'),WIRE,'OWN-SALE','UTC')
    result=asyncio.run(query())
    assert result['sourceSystem']==settings.erp_connection_id
    assert result['order']['order_sn']=='OWN-SALE'
    assert 'TEACHING_ERP' not in str(result)


def test_platform_shipping_plan_create_submit_and_readback(client):
    store,wh,supplier,person,product=seed(client)
    transport,settings=connection(client)
    values={'warehouse_name':wh['name'],'channel':'TEST CHANNEL','destination':'TEST DESTINATION',
        'shipment_id':None,'etd':None,'eta':None,'source_recommendation_no':None,
        'item_list':[{'sku':product['sku'],'quantity':2}]}
    source={'erpStoreName':store['store_name']}
    body=create_body('SHIPPING_PLAN',values,source,'TEST-SHIP')
    async def run():
        async with FormClient(settings,transport=transport) as remote:
            row=await remote.write('POST','/api/v1/shipping-plans',body)
            await remote.write('POST',f"/api/v1/workflows/shipping-plans/{row['id']}/submit",{})
            class Gateway:
                async def detail(self,resource,rid):return await remote._get(f'/api/v1/{resource}/{rid}')
                async def authorize(self):return None
            executor=BusinessFormExecutions(SimpleNamespace(settings=settings))
            return await executor._verify(Gateway(),'SHIPPING_PLAN',values,source,'shipping-plans',row['id'],body)
    receipt=asyncio.run(run())
    assert receipt['erpApprovalStatus']=='审批中' and receipt['erpNo']=='BF-TEST-SHIP'


def test_platform_actual_receipt_links_generated_inbound(client):
    store,wh,supplier,person,product=seed(client)
    # Progress the purchase only in this isolated fixture; real approval is covered by test_erp.
    db=client.app.state.db;service=client.app.state.service
    with db.transaction() as conn:
        actor=client.app.state.security.account(conn,1)
        po=service.create(conn,'purchase-orders',{'order_sn':'PO-RECEIPT','supplier_name':supplier['name'],
            'warehouse_name':wh['name'],'store_id':store['id'],'item_list':[{'sku':product['sku'],'quantity':2}]},actor,internal=True)
        service.change(conn,'purchase-orders',po['id'],{'status_text':'待到货','pending_qty':2},actor,internal=True)
    delivery=create(client,'supplier-deliveries',{'delivery_no':'DEL-RECEIPT','purchase_order_sn':po['order_sn'],
        'warehouse_name':wh['name'],'supplier_name':supplier['name'],'store_id':store['id'],
        'item_list':[{'sku':product['sku'],'quantity':2}]})
    transport,settings=connection(client)
    async def run():
        async with FormClient(settings,transport=transport) as remote:
            await remote.write('POST',f"/api/v1/workflows/supplier-deliveries/{delivery['id']}/receive",
                {'item_list':[{'sku':product['sku'],'quantity':2}]})
            gateway=object.__new__(FormGateway)
            gateway.client=remote;gateway.c=SimpleNamespace(settings=settings);gateway.profile=profile(store)
            gateway.store=gateway.profile['stores'][0];gateway.shared=True
            executor=BusinessFormExecutions(SimpleNamespace(settings=settings))
            return await executor._verify(gateway,'SUPPLIER_RECEIPT',{'item_list':[{'sku':product['sku'],'quantity':2}]},
                {'row':{'purchase_order_sn':po['order_sn']}},'supplier-deliveries',delivery['id'],None)
    # The real gateway rechecks authorization; use the fixture's frozen identity without touching live Agent DB.
    original=FormGateway.authorize
    async def authorize(_):return None
    FormGateway.authorize=authorize
    try:receipt=asyncio.run(run())
    finally:FormGateway.authorize=original
    assert receipt['inboundNo']=='IN-DEL-RECEIPT'
    assert client.get('/api/v1/inventory').json()['total']==0


def test_platform_outbound_preflight_and_readback(client, monkeypatch):
    store,wh,supplier,person,product=seed(client)
    create(client,'inventory',{'sku':product['sku'],'wid':wh['id'],'warehouse_name':wh['name'],
        'store_id':store['id'],'quantity':5,'available':5,'reserved':0,'frozen':0,'defective':0,'unavailable_other':0})
    outbound=create(client,'outbound-orders',{'order_sn':'OWN-OUT','warehouse_name':wh['name'],
        'store_id':store['id'],'item_list':[{'sku':product['sku'],'quantity':2}]})
    transport,settings=connection(client)
    async def authorize(_):return None
    monkeypatch.setattr(FormGateway,'authorize',authorize)
    async def run():
        async with FormClient(settings,transport=transport) as remote:
            gateway=object.__new__(FormGateway)
            gateway.client=remote;gateway.c=SimpleNamespace(settings=settings);gateway.profile=profile(store)
            gateway.store=gateway.profile['stores'][0];gateway.shared=True;gateway.mapping_hash=digest(gateway.profile)
            row=await gateway.source('outbound-orders',outbound['id'])
            source={'resource':'outbound-orders','id':outbound['id'],'rowHash':digest(row),'mappingHash':gateway.mapping_hash}
            values={'item_list':[{'sku':product['sku'],'quantity':2}]}
            await gateway.preflight('OUTBOUND_CONFIRM',values,source)
            receipt=await gateway.write('POST','/api/v1/stock/outbound-orders/confirm',{'ids':[outbound['id']]})
            assert receipt['success']==1 and receipt['fail']==0
            assert (await gateway.detail('outbound-orders',outbound['id']))['status_text']=='已出库'
    asyncio.run(run())
    assert client.get('/api/v1/inventory').json()['items'][0]['quantity']==3
