"""Authorized product directory with stable pages and current source verification."""

from collections import defaultdict

from commerce_hub.contracts.assistant import AssistantResponse
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.modules.integrations.inventory import (
    combine_bundles, load_bundles, selected_stores, verify_inventory_origin,
)


class CatalogTool:
    def __init__(self, container):
        self.c = container

    async def query(self, scope, slots):
        CurrentAccess(self.c.db).check(scope.to_wire())
        ids = selected_stores(self.c, scope, [slots.store_id] if slots.store_id else [])
        if not ids:
            raise HubError('INVENTORY_STORE_DENIED', 403)
        values, refs = load_bundles(self.c, scope, ids)
        await verify_inventory_origin(self.c, scope, values)
        bundle = combine_bundles(values)
        group = bundle['resources'].get('products', {})
        response = AssistantResponse(request_id='', status='NO_EVIDENCE', route='PRODUCT_LIST', slots=slots,
                                     as_of=bundle['stockObservedAt'], captured_at=bundle['capturedAt'])
        if group.get('status') != 'AVAILABLE':
            response.answer = '当前商品目录尚不可用，请刷新 ERP 数据后重试。'
            response.limitations = [group.get('reason') or 'PRODUCT_CATALOG_UNAVAILABLE']
            return response
        by_sku = defaultdict(list)
        for product in group.get('records', []):
            if slots.sku and not slots.all_products and product['sku'].casefold() != slots.sku.casefold():
                continue
            by_sku[product['sku']].append(product)
        fields = ('productId', 'productName', 'variantName', 'color', 'size', 'category', 'unit')
        products = []
        for sku, variants in by_sku.items():
            item = {'sku': sku}
            conflicts = []
            for field in fields:
                candidates = {p.get(field) for p in variants}
                item[field] = next(iter(candidates)) if len(candidates) == 1 else None
                if len(candidates) > 1:
                    conflicts.append(field)
            item['metadataConflicts'] = conflicts
            products.append(item)
        products.sort(key=lambda p: (str(p['productId'] or p['sku']), p['sku']))
        total = len(products)
        pages = max(1, (total + slots.page_size - 1) // slots.page_size)
        slots.page = min(slots.page, pages)
        response.facts = {
            'listingKind': 'catalog',
            'products': products[(slots.page - 1) * slots.page_size:slots.page * slots.page_size],
            'pagination': {'page': slots.page, 'pageSize': slots.page_size, 'totalRows': total,
                           'totalSkus': total, 'hasMore': slots.page < pages},
            'productCount': len({p['productId'] or p['sku'] for p in products}),
            'storeIds': ids,
            'source': {'sourceMode': bundle['sourceMode'], 'datasetKind': bundle['datasetKind'],
                       'coverage': group.get('coverage'), 'reason': group.get('reason')},
        }
        CurrentAccess(self.c.db).check(scope.to_wire())
        fresh_values, fresh_refs = load_bundles(self.c, scope, ids)
        if refs != fresh_refs or not refs and digest(values) != digest(fresh_values):
            raise HubError('SOURCE_CHANGED', 409)
        if not products:
            response.answer = '当前授权范围内未查到商品记录。'
            return response
        response.status, response.verification = 'ANSWERED', 'DETERMINISTIC'
        scope_name = '当前店铺' if slots.store_id else '当前工作空间的授权店铺'
        coverage = '目录覆盖不完整，当前已采集' if group.get('coverage') != 'COMPLETE' else '共'
        response.answer = (f'{scope_name}{coverage} {total} 个商品规格（SKU），'
                           f'现显示第 {slots.page} / {pages} 页。可用下方按钮或发送“下一页”查看其余商品。')
        response.evidence = [
            {'title': '商品目录只读快照', 'id': ref['version'], 'version': ref['version'],
             'contentHash': ref['version'], 'capturedAt': ref['capturedAt'],
             'url': ref['url'], 'storeId': ref['storeId']}
            for ref in refs
        ] or [{'title': '合成商品目录示例', 'version': digest(values), 'contentHash': digest(values),
               'capturedAt': bundle['capturedAt'], 'locator': 'SYNTHETIC_FIXTURE:products'}]
        response.limitations = list(bundle.get('notices', []))
        if group.get('coverage') != 'COMPLETE':
            response.limitations.append(group.get('reason') or '商品目录尚未完整采集。')
        return response
