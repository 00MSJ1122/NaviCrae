"""Local-only delivery audit. Never sends requests to the teaching ERP."""
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import MetaData, func, select

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent / 'commerce-ai-hub'
sys.path[:0] = [str(ROOT), str(HUB / 'src')]
os.chdir(HUB)

from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database
from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient
from commerce_hub.modules.integrations.adapters.teaching_erp.forms import FormClient
from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient as PurchaseClient
from commerce_hub.bootstrap.container import Container


async def clients(settings):
    result = {}
    for name, cls in [('serviceAgent', ErpClient), ('formSubmission', FormClient)]:
        async with cls(settings) as remote:
            me = await remote.me()
            result[name] = {'connectionId': me.get('connectionId'), 'actorId': me['id']}
            assert me.get('connectionId') == settings.erp_connection_id
    c = Container(settings)
    options = c.replenishment_erp_options()
    remote = PurchaseClient(options)
    try:
        await remote.check_auth()
        result['purchaseSubmission'] = {'authenticated': True, 'baseUrl': str(options.ERP_BASE_URL)}
    finally:
        close = getattr(remote, 'aclose', None)
        if close:
            await close()
    return result


def main():
    settings = Settings()
    assert settings.erp_base_url == 'http://127.0.0.1:8020/lingxing-erp'
    assert settings.erp_connection_id == 'OWN_ERP_20261115'
    result = {'checkedAt': datetime.now(timezone.utc).isoformat(), 'teachingErpRequests': 0,
              'connectionId': settings.erp_connection_id, 'clients': asyncio.run(clients(settings))}
    db = Database(settings)
    assert (db.engine.url.host, db.engine.url.port, db.engine.url.database) == ('127.0.0.1', 13308, 'commerce_hub_agents')
    meta = MetaData(); meta.reflect(db.engine)
    with db.engine.connect() as c:
        facts = meta.tables['fact_record']
        result['teachingFactsRemaining'] = c.scalar(select(func.count()).select_from(facts).where(facts.c.source_system.like('TEACHING_ERP%')))
        result['remainingFactSources'] = [dict(r) for r in c.execute(select(facts.c.source_system, func.count().label('count')).group_by(facts.c.source_system)).mappings()]
        result['preservedCounts'] = {name: c.scalar(select(func.count()).select_from(t)) for name, t in meta.tables.items()
            if name in {'actor', 'knowledge_document'} or name.startswith(('company_knowledge', 'internal_document'))}
    assert result['teachingFactsRemaining'] == 0
    with httpx.Client(timeout=20, trust_env=False) as http:
        login = http.post(settings.erp_base_url+'/api/auth-server/oauth/access-token', json={
            'appId': settings.erp_username.get_secret_value(), 'appSecret': settings.erp_password.get_secret_value()})
        login.raise_for_status()
        headers = {'Authorization': 'Bearer '+login.json()['data']['access_token']}
        structure = http.get(settings.erp_base_url+'/api/local/structure', headers=headers)
        structure.raise_for_status(); structure = structure.json()
        result['erpStructure'] = structure
        assert all(n == 0 for n in structure['business_counts'].values()), 'ERP_BUSINESS_DATABASE_MUST_REMAIN_EMPTY'
        for name, path in [('agentHealth', 'http://127.0.0.1:8015/health/ready'), ('erpHealth', settings.erp_base_url+'/healthz')]:
            response = http.get(path); response.raise_for_status(); result[name] = response.json()
        login = http.post('http://127.0.0.1:8015/auth/login', headers={'Origin': settings.allowed_origin},
            json={'username': 'support-a', 'password': settings.demo_password_a.get_secret_value()})
        login.raise_for_status(); csrf = login.json()['csrfToken']
        for name, path in [('inventoryConfig', '/api/v1/replenishment/inventory/config'),
                           ('operationsConfig', '/api/v1/operations/config'), ('skuCatalog', '/api/v1/replenishment/skus')]:
            response = http.get('http://127.0.0.1:8015'+path); response.raise_for_status(); result[name] = response.json()
        assert result['inventoryConfig']['mappingRequired'] is True
        assert result['inventoryConfig']['options']['skus'] == []
        assert result['operationsConfig']['stores'] == []
        http.post('http://127.0.0.1:8015/auth/logout', headers={'Origin': settings.allowed_origin, 'X-CSRF-Token': csrf}).raise_for_status()
    path = ROOT/'var/delivery/verification.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding='utf8')
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
