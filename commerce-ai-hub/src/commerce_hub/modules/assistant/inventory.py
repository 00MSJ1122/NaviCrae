"""Thin assistant adapter over the existing Decimal inventory query and origin guards."""
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from commerce_hub.contracts.assistant import AssistantResponse
from commerce_hub.contracts.inventory import InventoryQuery
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.modules.domain.inventory.query import query_inventory
from commerce_hub.modules.integrations.inventory import selected_stores, load_bundles, combine_bundles, verify_inventory_origin, completed_bundles


def resolve_period(expression, now=None):
    zone = ZoneInfo('Asia/Shanghai')
    current = datetime.fromisoformat(now.replace('Z', '+00:00')).astimezone(zone) if now else datetime.now(zone)
    today = current.date()
    dates = re.findall(r'\d{4}-\d{2}-\d{2}', expression or '')
    if dates:
        try:
            first, last = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
            if len(dates) > 2 or first > last or (last - first).days >= 365:
                return None
            return first.isoformat(), last.isoformat()
        except ValueError:
            return None
    expression = expression or ''
    if '上个月' in expression or '上月' in expression:
        last = today.replace(day=1) - timedelta(days=1)
        first = last.replace(day=1)
    elif any(term in expression for term in ('本月', '这个月', '本个月')):
        first, last = today.replace(day=1), today
    elif '上周' in expression:
        last = today - timedelta(days=today.weekday() + 1)
        first = last - timedelta(days=6)
    elif '本周' in expression:
        first, last = today - timedelta(days=today.weekday()), today
    elif '昨天' in expression:
        first = last = today - timedelta(days=1)
    elif '今天' in expression:
        first = last = today
    elif match := re.search(r'最近(\d{1,3})天', expression):
        days = int(match.group(1))
        if not 1 <= days <= 365:
            return None
        first, last = today - timedelta(days=days - 1), today
    else:
        return None
    return first.isoformat(), last.isoformat()


class InventoryTool:
    def __init__(self, c):
        self.c = c

    async def query(self, scope, slots, question=''):
        CurrentAccess(self.c.db).check(scope.to_wire())
        if slots.store_id:
            scope.require_store(slots.store_id)
        response = AssistantResponse(request_id='', status='NO_EVIDENCE', route='INVENTORY', slots=slots,
            usage={'currency': 'CNY', 'knownCost': '0', 'uncertainCost': '0', 'realProviderSends': 0})
        if not all((slots.sku or slots.all_products, slots.store_id, slots.date_from, slots.date_to)):
            response.answer = '请明确 SKU、店铺和查询期间；库存观察时点与期间销量分别呈现。'
            return response
        query = InventoryQuery(skus=[] if slots.all_products else [slots.sku], storeIds=[slots.store_id],
                               dateFrom=slots.date_from, dateTo=slots.date_to,
                               warehouseIds=[slots.warehouse] if slots.warehouse else [],
                               page=slots.page if slots.all_products else 1,
                               pageSize=slots.page_size if slots.all_products else 200)
        ids = selected_stores(self.c, scope, [slots.store_id])
        values, refs = load_bundles(self.c, scope, ids, slots.date_from, slots.date_to)
        await verify_inventory_origin(self.c, scope, values)
        bundle = combine_bundles(completed_bundles(self.c, scope, values, refs))
        result = query_inventory(bundle, query.model_dump())
        if slots.all_products:
            pages = max(1, (result['pagination']['totalRows'] + slots.page_size - 1) // slots.page_size)
            if slots.page > pages:
                slots.page = pages
                query.page = pages
                result = query_inventory(bundle, query.model_dump())
            result['listingKind'] = 'inventory'
        CurrentAccess(self.c.db).check(scope.to_wire())
        _, fresh = load_bundles(self.c, scope, ids, slots.date_from, slots.date_to)
        if [r['version'] for r in refs] != [r['version'] for r in fresh]:
            raise HubError('SOURCE_CHANGED', 409)
        response.facts = result
        response.as_of, response.captured_at = bundle['stockObservedAt'], bundle['capturedAt']
        if not result['rows']:
            # Existing query's empty aggregate has mathematical zero; do not expose that as observed stock.
            response.facts = {'rows': [], 'source': result['source']}
            response.answer = ('未查到当前范围内的商品库存记录；这不代表库存为零。' if slots.all_products
                               else '未查到该 SKU 的匹配库存记录；这不代表库存为零。')
            return response
        response.status, response.verification = 'ANSWERED', 'DETERMINISTIC'
        summary = result['summary']['metrics']
        def display(name):
            metric = summary[name]
            unit = {'piece': '件', 'pieces': '件', 'quantity': '件', 'box': '箱', 'kg': '千克'}.get(metric['unit'], '')
            return metric['value'] + unit if metric['value'] is not None else '待核实'
        name = result['rows'][0].get('productName') or '这款商品'
        if '在途' in question:
            stock_text = f"目前在途 {display('inTransit')}，现有库存 {display('stock')}，其中可售 {display('available')}。"
        elif '冻结' in question:
            stock_text = f"目前冻结库存 {display('frozen')}，可售库存 {display('available')}。"
        else:
            stock_text = f"当前有库存 {display('stock')}，其中可售 {display('available')}；另有 {display('inTransit')} 在途，冻结库存为 {display('frozen')}。"
        if slots.all_products:
            paging = result['pagination']
            pages = max(1, (paging['totalRows'] + slots.page_size - 1) // slots.page_size)
            response.answer = (f"当前范围共 {paging['totalSkus']} 个商品规格（SKU），{paging['totalRows']} 条店仓记录。"
                               f"现显示第 {slots.page} / {pages} 页，可继续翻页查看全部结果。\n"
                               f"{stock_text}\n{slots.date_from} 至 {slots.date_to} 共售出 {display('salesQty')}。")
        else:
            response.answer = f"{name}（货号 {slots.sku}）{stock_text}\n{slots.date_from} 至 {slots.date_to} 共售出 {display('salesQty')}。"
        response.evidence = [
            {'title': '库存只读快照', 'id': ref['version'], 'version': ref['version'], 'contentHash': ref['version'],
             'capturedAt': ref['capturedAt'], 'url': ref['url'], 'storeId': ref['storeId']}
            for ref in refs
        ] or [{'title': '合成库存示例', 'version': digest(bundle), 'contentHash': digest(bundle),
               'capturedAt': bundle['capturedAt'], 'locator': 'SYNTHETIC_FIXTURE:inventory', 'storeId': slots.store_id}]
        response.limitations = list(bundle.get('notices', [])) + [
            '库存指标直接复用现有查询服务，未调用模型；未知字段保持未知。',
            '来源：ERP 业务数据' if bundle['sourceMode'] == 'erp-readonly' else '来源：本地合成资料',
        ]
        return response
