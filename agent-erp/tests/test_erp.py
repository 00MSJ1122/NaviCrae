import json
import pytest
from fastapi.testclient import TestClient
from erp.app import create_app
from erp.database import Database, environment


@pytest.fixture
def client(tmp_path):
    database = Database('sqlite:///'+str(tmp_path/'isolated.sqlite'))
    app = create_app(database)
    with TestClient(app) as client:
        result = client.post('/api/auth-server/oauth/access-token', json={
            'appId': environment()['ERP_ADMIN_USER'], 'appSecret': environment()['ERP_ADMIN_PASSWORD']})
        assert result.status_code == 200, result.text
        client.headers['Authorization'] = 'Bearer '+result.json()['data']['access_token']
        yield client


def create(client, resource, body):
    result = client.post('/api/local/records/'+resource, json=body)
    assert result.status_code == 200, result.text
    return result.json()


def seed(client):
    store = create(client, 'store-authorizations', {'store_name': 'TEST SHOP', 'platform': 'Amazon', 'site': 'US'})
    wh = create(client, 'warehouses', {'warehouse_code': 'TEST WH', 'name': 'TEST WAREHOUSE', 'time_zone': 'UTC'})
    supplier = create(client, 'suppliers', {'supplier_code': 'SUP TEST', 'name': 'TEST SUPPLIER'})
    person = create(client, 'users', {'username': 'buyer-test', 'name': 'Buyer'})
    product = create(client, 'products', {'sku': 'TEST-SKU', 'name': 'TEST PRODUCT', 'supplier_name': supplier['name'], 'cost': 2})
    return store, wh, supplier, person, product


def test_empty_structure_and_unknowns(client):
    structure = client.get('/api/local/structure').json()
    assert structure['business_counts']['products'] == 0
    assert structure['business_counts']['users'] == 0
    p = create(client, 'products', {'sku': 'UNKNOWN', 'cost': None})
    assert p['cost'] is None and p['moq'] is None and p['default_carton_qty'] is None
    p = create(client, 'products', {'sku': 'ZERO', 'cost': 0, 'moq': 0})
    assert p['cost'] == 0 and p['moq'] == 0
    issues = client.get('/api/local/quality').json()['items']
    assert any(i['id'] == 1 and 'moq' in i['fields'] for i in issues)
    for resource in structure['business_counts']:
        result = client.get('/api/v1/'+resource)
        assert result.status_code == 200, (resource, result.text)


def test_import_preview_atomic_and_duplicates(client):
    body = {'rows': [{'sku': 'A'}, {'sku': 'A'}], 'preview': False}
    result = client.post('/api/local/import/products', json=body).json()
    assert not result['committed'] and result['errors'][0]['row'] == 2
    assert client.get('/api/v1/products').json()['total'] == 0
    body = {'rows': [{'sku': 'A', 'cost': 0}, {'sku': 'B'}], 'preview': True}
    assert client.post('/api/local/import/products', json=body).json()['valid']
    assert client.get('/api/v1/products').json()['total'] == 0
    body['preview'] = False
    assert client.post('/api/local/import/products', json=body).json()['committed']
    assert client.get('/api/v1/products').json()['total'] == 2


def test_purchase_to_receipt_inventory_idempotency(client):
    store, wh, supplier, person, product = seed(client)
    plan = create(client, 'replenishment', {'recommendation_no': 'RP-T', 'sku': product['sku'], 'suggested_qty': 10})
    po = create(client, 'purchase-orders', {'order_sn': 'PO-T', 'supplier_name': supplier['name'],
        'warehouse_name': wh['name'], 'store_id': store['id'], 'store_name': store['store_name'], 'source_plan_no': plan['recommendation_no'],
        'purchase_user': person['username'], 'purchase_currency': 'CNY', 'planned_arrival': '2026-12-01',
        'amount': '20', 'item_list': [{'sku': product['sku'], 'quantity': 10, 'unit_price': '2.00'}]})
    path = '/api/v1/workflows/purchase-orders/'+str(po['id'])
    assert client.post(path+'/submit', json={}).status_code == 409
    result = client.put('/api/local/records/purchase-orders/'+str(po['id']), json={'tax_rate': 0, 'freight': 0, 'other_fee': 0})
    assert result.status_code == 200, result.text
    assert client.post(path+'/submit', json={}).json()['data']['status_text'] == '待审核'
    approval = client.get('/api/v1/approvals').json()['items'][0]
    decide = '/api/v1/workflows/approvals/'+str(approval['id'])+'/decide'
    assert client.post(decide, json={'decision': 'approve'}).status_code == 409
    admin_token = client.headers['Authorization']
    account = client.post('/api/v1/access/accounts', json={'username': 'reviewer', 'password': 'test-review-password', 'role_id': 1}).json()
    assert account['id'] == 2
    login = client.post('/api/auth-server/oauth/access-token', json={'appId': 'reviewer', 'appSecret': 'test-review-password'}).json()
    client.headers['Authorization'] = 'Bearer '+login['data']['access_token']
    assert client.post(decide, json={'decision': 'approve'}).status_code == 200
    client.headers['Authorization'] = admin_token
    assert client.post(path+'/place-order', json={}).json()['data']['pending_qty'] == 10
    receipt = create(client, 'supplier-deliveries', {'delivery_no': 'DEL-T', 'purchase_order_sn': po['order_sn'],
        'supplier_name': supplier['name'], 'warehouse_name': wh['name'], 'store_id': store['id'],
        'item_list': [{'sku': product['sku'], 'quantity': 10, 'received_qty': 10}]})
    receive = '/api/v1/workflows/supplier-deliveries/'+str(receipt['id'])
    received = client.post(receive+'/receive', json={})
    assert received.status_code == 200, received.text
    inbound = received.json()['data']['inbound']
    assert client.get('/api/v1/inventory').json()['total'] == 0
    confirm = '/api/v1/stock/inbound-orders/confirm'
    assert client.post(confirm, json={'ids': [inbound['id']]}).json()['data']['fail'] == 1
    inspected = client.post(receive+'/inspect', json={'item_list': [{'sku': product['sku'], 'available_qty': 9, 'defective_qty': 1}]})
    assert inspected.status_code == 200, inspected.text
    for _ in range(2):
        assert client.post(confirm, json={'ids': [inbound['id']]}).json()['data']['success'] == 1
    inv = client.get('/api/v1/stock/balances').json()['items']
    assert len(inv) == 1 and inv[0]['quantity'] == 10 and inv[0]['available'] == 9 and inv[0]['defective'] == 1
    assert client.get('/api/v1/stock/ledger').json()['total'] == 1


def test_stock_batch_rollback_and_count_lock(client):
    store, wh, supplier, person, product = seed(client)
    inv = create(client, 'inventory', {'sku': product['sku'], 'wid': wh['id'], 'warehouse_name': wh['name'],
        'store_id': store['id'], 'quantity': 5, 'available': 5, 'defective': 0, 'reserved': 0, 'frozen': 0, 'unavailable_other': 0})
    outbound = create(client, 'outbound-orders', {'order_sn': 'O-T', 'warehouse_name': wh['name'],
        'store_id': store['id'], 'item_list': [{'sku': product['sku'], 'quantity': 6}]})
    path = '/api/v1/stock/outbound-orders/confirm'
    assert client.post(path, json={'ids': [outbound['id']]}).json()['data']['fail'] == 1
    assert client.get('/api/v1/inventory').json()['items'][0]['available'] == 5
    assert client.get('/api/v1/stock/ledger').json()['total'] == 0
    count = client.post('/api/v1/stock-counts', json={'count_no': 'COUNT-T', 'warehouse_id': wh['id'], 'reason': 'test count'}).json()
    client.put('/api/local/records/outbound-orders/'+str(outbound['id']), json={'item_list': [{'sku': product['sku'], 'quantity': 1}]})
    result = client.post(path, json={'ids': [outbound['id']]}).json()['data']
    assert result['fail'] == 1 and '盘点' in result['failList'][0]['message']


def test_authorization_and_revoked_sessions(client):
    admin = client.headers['Authorization']
    account = client.post('/api/v1/access/accounts', json={'username': 'read', 'password': 'test-read-password', 'role_id': 2}).json()
    login = client.post('/api/auth-server/oauth/access-token', json={'appId': 'read', 'appSecret': 'test-read-password'}).json()
    client.headers['Authorization'] = 'Bearer '+login['data']['access_token']
    assert client.get('/api/v1/products').status_code == 200
    assert client.post('/api/v1/products', json={'sku': 'DENIED'}).status_code == 403
    client.headers['Authorization'] = admin
    assert client.put('/api/v1/access/accounts/'+str(account['id']), json={'enabled': False}).status_code == 200
    client.headers['Authorization'] = 'Bearer '+login['data']['access_token']
    assert client.get('/api/v1/products').status_code == 401


def test_sales_partial_shipping_freeze_return_refund_and_replay(client):
    store, wh, supplier, person, product = seed(client)
    create(client,'inventory',{'sku':product['sku'],'wid':wh['id'],'warehouse_name':wh['name'],
        'store_id':store['id'],'quantity':10,'available':10,'defective':0,'reserved':0,'frozen':0,'unavailable_other':0})
    order=create(client,'sales-orders',{'order_sn':'SALE-FLOW','store_id':store['id'],'store_name':store['store_name'],
        'platform':store['platform'],'site':store['site'],'shipping_warehouse':wh['name'],'currency':'CNY','amount':6,
        'item_list':[{'sku':product['sku'],'quantity':2,'unit_price':3}]})
    path='/api/v1/sales-workflow/'+str(order['id'])
    batch={'reference':'SHIP-1','carrier':'TEST','tracking_no':'TRACK-1','item_list':[{'sku':product['sku'],'quantity':1}]}
    assert client.post(path+'/ship',json=batch).status_code==409
    assert client.post(path+'/record-payment',json={'reference':'PAID-1','amount':6,'currency':'CNY'}).status_code==200
    assert client.post(path+'/ship',json=batch).json()['data']['state']=='partially-shipped'
    assert client.post(path+'/ship',json=batch).status_code==200
    assert client.get('/api/v1/stock/ledger').json()['total']==1
    assert client.post(path+'/freeze',json={}).json()['data']['state']=='frozen-partially-shipped'
    assert client.post(path+'/ship',json={**batch,'reference':'SHIP-2'}).status_code==409
    assert client.post(path+'/unfreeze',json={}).status_code==200
    assert client.post(path+'/ship',json={**batch,'reference':'SHIP-2'}).json()['data']['state']=='shipped'
    ret=client.post('/api/v1/sales-returns',json={'return_no':'RET-1','order_id':order['id'],'currency':'CNY',
        'refund_amount':3,'reason':'actual return','item_list':[{'sku':product['sku'],'quantity':1}]}).json()['data']
    rp='/api/v1/sales-returns/'+str(ret['id'])
    assert client.post(rp+'/authorize',json={}).status_code==200
    assert client.post(rp+'/receive',json={'quality_list':[{'sku':product['sku'],'good_qty':1}]}).status_code==409
    assert client.post(rp+'/receive',json={'quality_list':[{'sku':product['sku'],'good_qty':1,'bad_qty':0}]}).status_code==200
    refund={'reference':'REFUND-1','amount':3,'currency':'CNY'}
    assert client.post(rp+'/refund',json=refund).json()['data']['refund_view']['actual']['matched']
    assert client.post(rp+'/refund',json=refund).status_code==200
    assert client.get('/api/v1/finance').json()['total']==2
    assert sum(r['quantity'] for r in client.get('/api/v1/inventory').json()['items'])==9


def test_fba_allocation_release_and_partial_receipt_protection(client):
    store, wh, supplier, person, product = seed(client)
    other = create(client, 'store-authorizations', {'store_name': 'OTHER SHOP', 'platform': 'Amazon', 'site': 'US'})
    other_inv = create(client, 'inventory', {'sku': product['sku'], 'wid': wh['id'], 'warehouse_name': wh['name'],
        'store_id': other['id'], 'quantity': 10, 'available': 10, 'defective': 0, 'reserved': 0, 'frozen': 0, 'unavailable_other': 0})
    inv=create(client,'inventory',{'sku':product['sku'],'wid':wh['id'],'warehouse_name':wh['name'],
        'store_id':store['id'],'quantity':10,'available':10,'defective':0,'reserved':0,'frozen':0,'unavailable_other':0})
    db,service=client.app.state.db,client.app.state.service
    with db.transaction() as conn:
        actor=client.app.state.security.account(conn,1)
        plan=service.create(conn,'shipping-plans',{'plan_no':'PLAN-FBA','store_id':store['id'],'store_name':store['store_name'],
            'warehouse_name':wh['name'],'destination':'TEST DEST','item_list':[{'sku':product['sku'],'quantity':3}]},actor,internal=True)
        service.change(conn,'shipping-plans',plan['id'],{'approval_status':'已通过','status_text':'待生成发货单'},actor,internal=True)
    pp='/api/v1/workflows/shipping-plans/'+str(plan['id'])
    assert client.post(pp+'/lock',json={}).status_code==200
    assert client.get('/api/v1/inventory/'+str(inv['id'])).json()['reserved']==3
    assert client.post(pp+'/release',json={}).json()['data']['fba_workflow']['allocation']['state']=='released'
    assert client.get('/api/v1/inventory/'+str(inv['id'])).json()['available']==10
    delivery=client.post(pp+'/create-delivery',json={}).json()['data']
    dp='/api/v1/workflows/fba-delivery-orders/'+str(delivery['id'])
    assert client.post(dp+'/allocate',json={}).status_code==200
    assert client.post(dp+'/dispatch',json={'carrier':'TEST','tracking_no':'FBA-TRACK'}).status_code==200
    assert client.post(dp+'/receive',json={'quantity':1,'request_key':'RCV-1'}).json()['data']['status_text']=='部分签收'
    assert client.post(dp+'/release',json={}).status_code==409
    assert client.post(dp+'/receive',json={'quantity':2,'request_key':'RCV-2'}).json()['data']['status_text']=='已签收'
    assert client.post(dp+'/receive',json={'quantity':2,'request_key':'RCV-2'}).status_code==200
    current=client.get('/api/v1/inventory/'+str(inv['id'])).json()
    assert current['quantity']==7 and current['available']==7 and current['reserved']==0
    untouched=client.get('/api/v1/inventory/'+str(other_inv['id'])).json()
    assert untouched['quantity']==10 and untouched['available']==10 and untouched['reserved']==0
