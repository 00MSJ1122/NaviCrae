import asyncio
from test_erp import client, create, seed
from test_agent_contracts import connection, profile
from commerce_hub.modules.integrations.adapters.teaching_erp.operations import OperationsClient
from commerce_hub.modules.integrations.adapters.teaching_erp.workspace_fields import collect_workspace_fields


def test_workspace_fields_persist_and_real_client_collects_exact_scope(client):
    shop, wh, sup, person, product = seed(client)
    order=create(client,'sales-orders',{'order_sn':'FIELDS-ORDER','store_id':shop['id'],'store_name':shop['store_name'],
        'shipping_warehouse':wh['name'],'promised_ship_at':'2026-11-03T00:00:00Z',
        'promised_delivery_at':'2026-11-07T00:00:00Z','allocated_qty':0,
        'item_list':[{'sku':product['sku'],'quantity':2,'allocated_qty':0}]})
    allocation=create(client,'order-allocations',{'store_id':shop['id'],'warehouse_id':wh['id'],'sku':product['sku'],
        'order_id':order['id'],'quantity':0,'status':'UNALLOCATED','proof':'test explicit evidence'})
    cohort=create(client,'quality-cohorts',{'store_id':shop['id'],'sku':product['sku'],
        'period_from':'2026-10-01T00:00:00Z','period_to':'2026-10-16T00:00:00Z','mature_at':'2026-10-30T00:00:00Z',
        'definition_id':'test-quality-v1','matured_orders':2,'quality_complaints':1,'proof':'test exact denominator'})
    bad=client.post('/api/local/records/quality-cohorts',json={**{k:v for k,v in cohort.items() if k in {'store_id','sku','period_from','period_to','mature_at','definition_id','matured_orders','quality_complaints','proof'}}, 'quality_complaints':3})
    assert bad.status_code==409
    assert client.get('/api/v1/sales-orders/'+str(order['id'])).json()['promised_ship_at']=='2026-11-03T00:00:00Z'
    transport,settings=connection(client)
    async def run():
        async with OperationsClient(settings,transport=transport) as remote:
            orders,ok=await remote.bounded_rows('sales-orders',{'store_id':shop['id']})
            assert ok
            p=profile(shop)
            return await collect_workspace_fields(remote,p,p['stores'][0],orders,[],{})
    result=asyncio.run(run())
    assert result['allocations']['coverage']=='COMPLETE' and result['allocations']['records'][0]['quantity']=='0'
    assert result['cohorts']['records'][0]['maturedOrders']=='2'
    assert result['trackingEvents']['records']==[]


def test_additive_migration_preserves_old_records(tmp_path):
    from sqlalchemy import create_engine,text,inspect
    from erp.database import Database
    url='sqlite:///'+str(tmp_path/'upgrade.sqlite')
    engine=create_engine(url)
    with engine.begin() as c:
        c.execute(text('CREATE TABLE sales_orders (id INTEGER PRIMARY KEY, order_sn TEXT)'))
        c.execute(text("INSERT INTO sales_orders (id, order_sn) VALUES (1,'PRESERVE')"))
    engine.dispose()
    db=Database(url)
    names={r['name'] for r in inspect(db.engine).get_columns('sales_orders')}
    assert {'promised_ship_at','promised_delivery_at','allocated_qty'}<=names
    with db.engine.connect() as c:
        assert c.execute(text('SELECT order_sn FROM sales_orders WHERE id=1')).scalar()=='PRESERVE'
    db.engine.dispose()
