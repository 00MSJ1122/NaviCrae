from commerce_hub.bootstrap.container import Container
from commerce_hub.contracts.inventory import CompletionCenterQuery
from tests.integration.test_api_reports import client_for


def test_center_without_dates_uses_latest_window_and_keeps_save_context(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    url = '/api/v1/replenishment/inventory/completion-center'
    result = client.post(url, json={'skus':['TEE-R-L'], 'pageSize':1})
    assert result.status_code == 200, result.text
    body = result.json()
    assert len(body['items']) == 1
    assert all(i['issues'] for i in body['items'])
    item = body['items'][0]
    assert (item['dateFrom'], item['dateTo']) == ('2026-11-01', '2026-11-10')
    saved = client.post('/api/v1/replenishment/inventory/completions', json={
        **{k:item[k] for k in ('sku','storeId','warehouseId','sourceVersion','dateFrom','dateTo')},
        'values':{'unitCost':'0'}, 'reason':'合同确认零价样品'})
    assert saved.status_code == 200, saved.text
    assert body['pagination']['totalRows'] >= 1


def test_each_store_uses_its_own_current_erp_window(seeded, monkeypatch):
    import copy
    from tests.integration.test_inventory_api import erp_snapshot
    from commerce_hub.modules.integrations.inventory import publish_inventory
    c, scope, first, _, _ = erp_snapshot(seeded, monkeypatch)
    second = copy.deepcopy(first)
    second['storeIds'] = ['SB']
    second['salesWindow'] = {'fromDate':'2026-11-02', 'toDate':'2026-11-10'}
    for resource in second['resources'].values():
        for row in resource['records']:
            if row.get('storeId') == 'SA': row['storeId'] = 'SB'
            if 'fromDate' in row: row['fromDate'] = '2026-11-02'
    publish_inventory(c, scope, second)
    result = client_for(c).post('/api/v1/replenishment/inventory/completion-center', json={})
    assert result.status_code == 200, result.text
    items = result.json()['items']
    assert {i['storeId'] for i in items} == {'SA','SB'}
    assert all(i['dateFrom'] == ('2026-11-01' if i['storeId'] == 'SA' else '2026-11-02') for i in items)


def test_no_date_query_still_validates_filters():
    import pytest
    from pydantic import ValidationError
    for data in ({'skus':['']}, {'dateFrom':'2026-11-01'}, {'page':0}):
        with pytest.raises(ValidationError): CompletionCenterQuery.model_validate(data)
