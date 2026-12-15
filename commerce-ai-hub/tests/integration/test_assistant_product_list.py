"""Complete product lists, conversation paging and source boundaries."""

import copy

import pytest
from sqlalchemy import select

from commerce_hub.bootstrap.container import Container
from commerce_hub.infrastructure.mysql import Actor
from tests.integration.test_api_reports import client_for
from tests.integration.test_assistant_api import post


def ask(client, question, key, previous=None, **extra):
    result = post(client, question, key, conversation=True,
                  **({'previousRequestId': previous} if previous else {}), **extra)
    assert result.status_code == 200, result.text
    return result.json()


def test_directory_lists_every_authorized_sku_without_requiring_a_product(seeded):
    from commerce_hub.modules.integrations.inventory import fixture_bundle

    c = Container(seeded.settings, seeded.db, seeded.store)
    result = ask(client_for(c), '把所有商品列出来', 'catalog-all')
    expected = {p['sku'] for p in fixture_bundle(seeded.scope, ['SA'])['resources']['products']['records']}
    assert result['route'] == 'PRODUCT_LIST' and result['status'] == 'ANSWERED'
    assert result['slots']['allProducts'] and result['slots']['sku'] is None
    assert {p['sku'] for p in result['facts']['products']} == expected
    assert result['facts']['pagination']['totalSkus'] == len(expected)
    assert result['evidence'] and result['verification'] == 'DETERMINISTIC'
    assert result['usage']['realProviderSends'] == 0


def test_directory_after_product_clarification_replaces_the_old_subject(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, 'Tee 库存多少', 'missing-variant')
    assert first['status'] == 'NEEDS_INPUT'
    result = ask(client, '把所有商品列出来', 'catalog-after-clarification', first['requestId'])
    assert result['status'] == 'ANSWERED' and result['route'] == 'PRODUCT_LIST'
    assert len(result['facts']['products']) == 4
    assert result['contextQuestion'] == '把所有商品列出来'


def test_all_inventory_drops_old_sku_and_warehouse_then_returns_all_rows(seeded):
    from commerce_hub.contracts.inventory import InventoryQuery
    from commerce_hub.modules.domain.inventory.query import query_inventory
    from commerce_hub.modules.integrations.inventory import fixture_bundle

    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, 'SKU TEE-R-M W1仓 库存多少', 'single-before-all')
    assert first['slots']['sku'] == 'TEE-R-M' and first['slots']['warehouse'] == 'W1'
    result = ask(client, '查询所有商品库存', 'all-inventory', first['requestId'])
    expected = query_inventory(fixture_bundle(seeded.scope, ['SA']), InventoryQuery(
        storeIds=['SA'], dateFrom='2026-11-01', dateTo='2026-11-10', pageSize=20).model_dump())
    assert result['status'] == 'ANSWERED' and result['slots']['sku'] is None
    assert result['slots']['warehouse'] is None
    assert result['facts']['rows'] == expected['rows']
    assert result['facts']['pagination'] == expected['pagination']
    assert result['facts']['listingKind'] == 'inventory'
    assert '货号 None' not in result['answer']


def test_directory_paging_reaches_the_whole_catalog_without_duplicates(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, '全部商品，每页 2 条', 'catalog-page-1')
    second = ask(client, '下一页', 'catalog-page-2', first['requestId'])
    first_skus = {p['sku'] for p in first['facts']['products']}
    second_skus = {p['sku'] for p in second['facts']['products']}
    assert len(first_skus) == len(second_skus) == 2
    assert first_skus.isdisjoint(second_skus)
    assert len(first_skus | second_skus) == first['facts']['pagination']['totalSkus']
    assert second['slots']['page'] == 2 and not second['facts']['pagination']['hasMore']
    back = ask(client, '上一页', 'catalog-page-back', second['requestId'])
    assert back['facts']['products'] == first['facts']['products']
    end = ask(client, '第 999 页', 'catalog-page-end', back['requestId'])
    assert end['facts']['products'] == second['facts']['products']
    assert end['slots']['page'] == 2
    assert client.get('/assistant/conversations/' + end['requestId']).status_code == 200
    assert post(client, '全部商品，每页 2 条', 'catalog-page-1', conversation=True).json() == first


def test_inventory_paging_preserves_period_and_store_and_summary(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, '所有商品库存，2026-11-01 至 2026-11-10，每页 2 条', 'inventory-page-1')
    second = ask(client, '下一页', 'inventory-page-2', first['requestId'])
    assert first['status'] == second['status'] == 'ANSWERED'
    assert first['facts']['summary'] == second['facts']['summary']
    assert first['slots']['dateFrom'] == second['slots']['dateFrom'] == '2026-11-01'
    assert first['slots']['dateTo'] == second['slots']['dateTo'] == '2026-11-10'
    assert first['slots']['storeId'] == second['slots']['storeId'] == 'SA'
    assert {r['id'] for r in first['facts']['rows']}.isdisjoint(r['id'] for r in second['facts']['rows'])
    specific = ask(client, 'SKU TEE-R-M 库存多少', 'specific-after-list', second['requestId'])
    assert specific['slots']['sku'] == 'TEE-R-M' and not specific['slots']['allProducts']
    assert {r['sku'] for r in specific['facts']['rows']} == {'TEE-R-M'}


def test_all_inventory_store_clarification_keeps_all_products(seeded):
    with seeded.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).store_ids = ['SA', 'SX']
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, '所有商品库存', 'store-needed')
    assert first['status'] == 'NEEDS_INPUT'
    second = ask(client, 'SA', 'store-selected', first['requestId'])
    assert second['status'] == 'ANSWERED' and second['slots']['allProducts']
    assert {r['storeId'] for r in second['facts']['rows']} == {'SA'}


def test_directory_combines_authorized_stores_but_never_accepts_other_store(seeded):
    with seeded.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).store_ids = ['SA', 'SX']
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    result = ask(client, '列出全部商品', 'both-stores')
    assert result['status'] == 'ANSWERED'
    assert set(result['facts']['storeIds']) == {'SA', 'SX'}
    assert len(result['facts']['products']) == result['facts']['pagination']['totalSkus'] == 4
    assert post(client, '列出全部商品', 'secret-store', storeId='SECRET').status_code == 403


def test_directory_revalidates_erp_scope_and_old_answer(seeded, monkeypatch):
    from tests.integration.test_inventory_api import erp_snapshot

    c, _, _, _, allowed = erp_snapshot(seeded, monkeypatch)
    client = client_for(c)
    first = ask(client, '把所有商品列出来', 'erp-directory', storeId='SA')
    assert first['status'] == 'ANSWERED'
    allowed.remove(2)
    assert post(client, '把所有商品列出来', 'erp-directory', conversation=True, storeId='SA').status_code == 403
    assert client.get('/assistant/conversations/' + first['requestId']).status_code == 403
    assert post(client, '把所有商品列出来', 'erp-directory-revoked', conversation=True, storeId='SA').status_code == 403


def test_directory_changed_snapshot_cannot_reuse_old_pages(seeded, monkeypatch):
    from commerce_hub.modules.integrations.inventory import publish_inventory
    from tests.integration.test_inventory_api import erp_snapshot

    c, scope, bundle, _, _ = erp_snapshot(seeded, monkeypatch)
    client = client_for(c)
    first = ask(client, '全部商品', 'erp-stale-directory', storeId='SA')
    changed = copy.deepcopy(bundle)
    from datetime import timedelta
    from commerce_hub.foundation.clock import iso, parse_time

    changed['capturedAt'] = iso(parse_time(bundle['capturedAt']) + timedelta(seconds=1))
    changed['resources']['products']['records'][0]['productName'] = 'Updated product'
    publish_inventory(c, scope, changed)
    assert client.get('/assistant/conversations/' + first['requestId']).status_code == 409
    assert post(client, '全部商品', 'erp-stale-directory', conversation=True, storeId='SA').status_code == 409


def test_directory_revoked_actor_denied(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, '所有商品', 'actor-before-revoke')
    with seeded.db.uow() as session:
        session.scalar(select(Actor).where(Actor.id == seeded.scope.actor_id)).auth_epoch += 1
    assert client.get('/assistant/conversations/' + first['requestId']).status_code == 401


@pytest.mark.parametrize('question', ['所有商品库存', '所有商品'])
def test_all_product_explicit_api_continuation_resolves_store(seeded, question):
    with seeded.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).store_ids = ['SA', 'SX']
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = post(client, question, 'api-first').json()
    if question == '所有商品':
        assert first['status'] == 'ANSWERED'
        return
    assert first['status'] == 'NEEDS_INPUT'
    second = post(client, question, 'api-second', continuationToken=first['clarification']['continuationToken'],
                  clarificationAnswer='店铺 SA').json()
    assert second['status'] == 'ANSWERED' and second['slots']['allProducts']


def test_bare_specific_product_after_directory_does_not_inherit_all_products(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    first = ask(client, '所有商品', 'all-before-bare-product')
    specific = ask(client, 'TEE-R-M 在途还有多少', 'bare-product-after-all', first['requestId'])
    assert specific['status'] == 'ANSWERED' and specific['slots']['sku'] == 'TEE-R-M'
    assert not specific['slots']['allProducts']
    assert {r['sku'] for r in specific['facts']['rows']} == {'TEE-R-M'}


def test_all_product_inventory_honors_explicit_warehouse_name(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    result = ask(client_for(c), 'North 仓的所有商品库存', 'all-explicit-warehouse')
    assert result['status'] == 'ANSWERED'
    assert result['slots']['warehouse'] == 'W1'
    assert {r['warehouseId'] for r in result['facts']['rows']} == {'W1'}
