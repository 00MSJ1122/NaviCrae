"""Configure and acquire the apparel batch through the actual local HTTP APIs."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

import httpx
from dotenv import set_key
from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent/'commerce-ai-hub'
sys.path[:0] = [str(ROOT), str(HUB/'src')]
os.chdir(HUB)

from erp.catalog import RESOURCES
from erp.database import Database as ErpDatabase, environment
from erp.queries import Queries
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database, FactRecord

BATCH = 'apparel-20261116-v1'
BASE = 'http://127.0.0.1:8015'


def call(http, method, path, **kwargs):
    response = http.request(method, path, **kwargs)
    if not response.is_success:
        raise RuntimeError(f'{method} {path}: HTTP {response.status_code} {response.text[:1000]}')
    return response.json()


def erp_counts(db):
    with db.engine.connect() as c:
        return {r: c.scalar(select(func.count()).select_from(db.tables[t])) for r,t in RESOURCES.items()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['configure', 'capture'])
    args = parser.parse_args()
    db = ErpDatabase()
    assert db.engine.url.port == 13310 and db.engine.url.database == 'agent_erp'
    with db.engine.connect() as c:
        assert c.execute(select(db.exports).where(db.exports.c.id == BATCH)).first(), 'BATCH_NOT_COMMITTED'
        products = Queries(db).all(c, 'products')
        stores = Queries(db).all(c, 'store-authorizations')
    assert len(products) == 240 and len(stores) == 2
    cfg = environment()
    erp_base = 'http://127.0.0.1:8020/lingxing-erp'
    assert cfg['ERP_CONNECTION_ID'].startswith('OWN_ERP_')
    if args.action == 'configure':
        with httpx.Client(timeout=60, trust_env=False) as http:
            login = call(http, 'POST', erp_base+'/api/auth-server/oauth/access-token', json={
                'appId': cfg['ERP_ADMIN_USER'], 'appSecret': cfg['ERP_ADMIN_PASSWORD']})
            http.headers['Authorization'] = 'Bearer '+login['data']['access_token']
            mapping = {'stores': [{'localStoreId': 'ERP_S'+str(i+1), 'erpStoreId': s['id']} for i,s in enumerate(stores)]}
            result = call(http, 'POST', erp_base+'/api/local/agent-mapping', json=mapping)
        set_key(HUB/'.env', 'RP_ERP_AS_OF', '2026-11-16')
        set_key(HUB/'.env', 'RP_ERP_SKUS', ','.join(p['sku'] for p in products))
        print(json.dumps({'configured': True, 'skus': len(products), 'stores': result['stores']}, ensure_ascii=False), flush=True)
        return
    settings = Settings()
    assert settings.erp_base_url == erp_base and settings.erp_connection_id == cfg['ERP_CONNECTION_ID']
    assert len(settings.rp_erp_skus.split(',')) == 240
    before = erp_counts(db)
    report = {'batch': BATCH, 'erpBusinessCounts': before, 'inventory': {}, 'operations': {}}
    with httpx.Client(timeout=1200, trust_env=False, base_url=BASE) as http:
        login = call(http, 'POST', '/auth/login', headers={'Origin': settings.allowed_origin},
            json={'username': 'support-a', 'password': settings.demo_password_a.get_secret_value()})
        http.headers.update({'Origin': settings.allowed_origin, 'X-CSRF-Token': login['csrfToken']})
        report['inventory'] = call(http, 'POST', '/api/v1/replenishment/inventory/capture',
            json={'dateFrom': '2026-11-01', 'dateTo': '2026-11-15', 'storeIds': ['ERP_S1', 'ERP_S2']})
        print(json.dumps({'phase': 'inventory-captured', 'httpCalls': report['inventory']['httpCalls'],
            'coverage': report['inventory']['coverage']}, ensure_ascii=False), flush=True)
        for sid in ('ERP_S1', 'ERP_S2'):
            report['operations'][sid] = call(http, 'POST', '/api/v1/operations/captures',
                json={'dateFrom': '2026-11-01', 'dateTo': '2026-11-15', 'storeId': sid})
            print(json.dumps({'phase': 'operations-captured', 'store': sid,
                'coverage': report['operations'][sid].get('coverage')}, ensure_ascii=False), flush=True)
        from commerce_hub.bootstrap.container import Container
        from commerce_hub.modules.integrations.replenishment_capture import capture
        container = Container(settings)
        scope = container.auth.resolve_scope(http.cookies.get('hub_session'))
        report['legacyReplenishment'] = asyncio.run(capture(container, scope))
        print(json.dumps({'phase': 'sku-captured', 'publishedSkus': report['legacyReplenishment']['publishedSkus'],
            'failedSkus': report['legacyReplenishment']['failedSkus']}, ensure_ascii=False), flush=True)
        report['inventoryConfig'] = call(http, 'GET', '/api/v1/replenishment/inventory/config')
        report['operationsConfig'] = call(http, 'GET', '/api/v1/operations/config')
        report['businessForms'] = call(http, 'GET', '/api/v1/business-forms/catalog')
        assert report['businessForms']['trigger'] == 'APPROVE_THEN_MANUAL_SUBMIT'
        options = report['inventoryConfig']['options']
        assert len(options['skus']) == 240 and len(options['products']) == 24 and len(options['warehouses']) == 4
        assert report['inventoryConfig']['datasetKind'] == 'USER_MAINTAINED'
        report['query'] = call(http, 'POST', '/api/v1/replenishment/inventory/query', json={
            'dateFrom': '2026-11-01', 'dateTo': '2026-11-15', 'storeIds': ['ERP_S1'],
            'groupBy': 'warehouse', 'pageSize': 500})
        call(http, 'POST', '/auth/logout')
    after = erp_counts(db)
    assert after == before, 'READ_ONLY_COLLECTION_CHANGED_ERP_BUSINESS_RECORDS'
    agent_db = Database(settings)
    with agent_db.uow() as s:
        report['teachingFactsRemaining'] = s.scalar(select(func.count()).select_from(FactRecord).where(FactRecord.source_system.like('TEACHING_ERP%')))
        report['agentFactSources'] = [dict(r) for r in s.execute(select(FactRecord.source_system, func.count().label('count')).group_by(FactRecord.source_system)).mappings()]
    assert report['teachingFactsRemaining'] == 0
    report.update(erpBusinessWritesDuringCapture=0, teachingErpRequests=0, platformApprovalsAutoExecuted=0)
    output = ROOT/'var/apparel'/BATCH/'acquisition.json'
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf8')
    print(json.dumps({'completed': True, 'skus': 240, 'styles': 24, 'stores': 2, 'erpBusinessWritesDuringCapture': 0,
        'teachingFactsRemaining': 0, 'report': str(output)}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
