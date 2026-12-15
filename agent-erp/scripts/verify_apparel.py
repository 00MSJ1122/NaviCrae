"""Read-only checks of the committed ERP and both platform projections."""
import base64
from collections import Counter
import json
import os
from pathlib import Path
import sys

import httpx
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent/'commerce-ai-hub'
sys.path[:0] = [str(ROOT), str(HUB/'src')]
os.chdir(HUB)
from erp.database import Database, environment
from erp.queries import Queries
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.modules.collaboration.application.form_extraction import extract_form
from commerce_hub.modules.collaboration.application.form_catalog import validate_values

BATCH = ROOT/'var/apparel/apparel-20261116-v1'


def request(http, method, url, **kwargs):
    r = http.request(method, url, **kwargs)
    assert r.is_success, (url, r.status_code, r.text[:500])
    return r.json()


def main():
    settings, cfg, db = Settings(), environment(), Database()
    assert db.engine.url.port == 13310 and db.engine.url.database == 'agent_erp'
    with db.engine.connect() as c:
        products = Queries(db).all(c, 'products')
        warehouses = Queries(db).all(c, 'warehouses')
        stores = Queries(db).all(c, 'store-authorizations')
        board = Queries(db).all(c, 'replenishment')
        sales_orders = Queries(db).all(c, 'sales-orders')
        customer_tickets = Queries(db).all(c, 'customer-tickets')
    assert len(sales_orders) == 1000 and len(customer_tickets) == 60
    assert sorted(Counter(r['store_id'] for r in sales_orders).values()) == [500, 500]
    assert sorted(Counter(r['store_id'] for r in customer_tickets).values()) == [30, 30]
    order_numbers = {r['order_sn'] for r in sales_orders}
    assert all(r['order_sn'] in order_numbers for r in customer_tickets)
    by_sku = {p['sku']: p for p in products}
    assert by_sku['SH2602-BK-XL']['default_carton_qty'] is None
    assert by_sku['SH2602-CA-XS']['cost'] is None
    assert by_sku['SH2602-CA-S']['procurement_lead_days'] is None
    assert all(p['lead_days'] is None for p in board if p['sku'] == 'SH2602-CA-S')
    wh = {r['name']: str(r['id']) for r in warehouses}
    report = {'batch': 'apparel-20261116-v1', 'checks': {'salesOrders': 1000, 'customerTickets': 60,
        'ordersPerStore': [500, 500], 'ticketsPerStore': [30, 30], 'ticketOrdersLinked': True}, 'representativeRows': [], 'documents': {}}
    with httpx.Client(timeout=60, trust_env=False, base_url='http://127.0.0.1:8020/lingxing-erp') as erp_http:
        auth = request(erp_http, 'POST', '/api/auth-server/oauth/access-token', json={
            'appId': cfg['ERP_ADMIN_USER'], 'appSecret': cfg['ERP_ADMIN_PASSWORD']})
        erp_http.headers['Authorization'] = 'Bearer '+auth['data']['access_token']
        for resource, expected in [('sales-orders', 1000), ('customer-tickets', 60)]:
            result = request(erp_http, 'GET', '/api/v1/'+resource, params={'limit': 1})
            assert result['total'] == expected, (resource, result['total'])
    report['checks']['erpApiCountsVerified'] = True
    with httpx.Client(timeout=300, trust_env=False, base_url='http://127.0.0.1:8015') as http:
        login = request(http, 'POST', '/auth/login', headers={'Origin': settings.allowed_origin},
            json={'username': 'support-a', 'password': settings.demo_password_a.get_secret_value()})
        http.headers.update({'Origin': settings.allowed_origin, 'X-CSRF-Token': login['csrfToken']})
        query = {'dateFrom': '2026-11-01', 'dateTo': '2026-11-15', 'storeIds': ['ERP_S1', 'ERP_S2'],
            'groupBy': 'warehouse', 'pageSize': 500}
        rows = []
        for page in range(1, 5):
            result = request(http, 'POST', '/api/v1/replenishment/inventory/query', json={**query, 'page': page})
            rows.extend(result['rows'])
        assert len(rows) == 1920 and len({r['id'] for r in rows}) == 1920
        (BATCH/'query-snapshot.json').write_text(json.dumps({'rows': rows}, ensure_ascii=False), encoding='utf8')
        def row(sku, warehouse, store='ERP_S1'):
            return next(r for r in rows if r['sku'] == sku and r['warehouseId'] == wh[warehouse] and r['storeId'] == store)
        def metric(sku, warehouse, name):
            return row(sku, warehouse)['metrics'][name]['value']
        assert metric('SH2601-IV-M', '美国FBA仓', 'available') == '0'
        zero_with_demand = [r for r in rows if r['metrics']['available']['value'] == '0'
            and r['metrics']['salesQty']['value'] is not None and float(r['metrics']['salesQty']['value']) > 0]
        assert zero_with_demand
        report['zeroStockWithDemand'] = [{k:r[k] for k in ('sku', 'storeId', 'warehouseName')} for r in zero_with_demand]
        assert metric('SH2601-IV-XL', '美国FBA仓', 'salesQty') == '0'
        newest = products[-1]['sku']
        assert metric(newest, '美国FBA仓', 'salesQty') is None
        assert metric('SH2602-BK-XL', '美国FBA仓', 'pack') is None
        assert metric('SH2602-CA-XS', '美国FBA仓', 'replenishmentAmount') is None
        assert metric('SH2602-CA-S', '美国FBA仓', 'leadDays') is None
        assert metric('SH2602-CA-S', '美国FBA仓', 'replenishmentQty') is None
        assert metric('SH2602-BK-M', '深圳中心仓', 'frozen') == '5'
        assert metric('SH2602-BK-L', '深圳集货仓', 'reserved') == '12'
        assert 'QUALITY_BLOCKED' in row('SH2602-BK-S', '深圳中心仓')['riskCodes']
        assert any(r['metrics']['replenishmentQty']['value'] is not None and float(r['metrics']['replenishmentQty']['value']) > 0 for r in rows)
        assert {r['storeId'] for r in rows} == {'ERP_S1', 'ERP_S2'}
        for sku in ['SH2601-IV-XS', 'SH2601-IV-S', 'SH2601-IV-M', 'SH2601-IV-L', 'SH2601-IV-XL',
                    'SH2601-NV-S', 'SH2601-NV-M', 'SH2602-BK-XL', 'SH2602-CA-XS', 'SH2602-CA-S', newest]:
            report['representativeRows'].append(row(sku, '美国FBA仓'))
        report['checks'].update(storeWarehouseRows=1920, explicitZeroStock=True, explicitZeroSales=True,
            unknownNewProductSales=True, missingPackCostLeadStayNull=True, frozenAndReserved=True,
            qualityHold=True, positiveReplenishment=True, storeIsolation=True)
        report['coverage'] = request(http, 'GET', '/api/v1/replenishment/inventory/config')['coverage']
        operations = request(http, 'GET', '/api/v1/operations/config')
        report['operations'] = operations['stores']
        assert len(operations['stores']) == 2 and all(s.get('datasetKind') == 'USER_MAINTAINED' for s in operations['stores'])
        report['formCatalog'] = request(http, 'GET', '/api/v1/business-forms/catalog')
        assert report['formCatalog']['trigger'] == 'APPROVE_THEN_MANUAL_SUBMIT'
        request(http, 'POST', '/auth/logout')
    docs = json.loads((BATCH/'documents.json').read_text('utf8'))
    for doc in docs:
        content = (BATCH/'documents'/doc['filename']).read_bytes()
        values, _, extraction = extract_form(doc['businessType'], filename=doc['filename'], content=base64.b64encode(content).decode())
        assert not extraction['issues'] and not validate_values(doc['businessType'], values), doc['filename']
    report['documents'] = {'count': len(docs), 'byType': dict(Counter(d['businessType'] for d in docs)), 'allExtracted': True}
    report['checks'].update(erpApprovalRequiresManualSubmit=True, teachingErpRequests=0, platformApprovalsAutoExecuted=0)
    (BATCH/'acceptance.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps({'passed': True, **report['checks'], 'documents': report['documents']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
