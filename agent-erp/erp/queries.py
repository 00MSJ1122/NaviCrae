import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import select
from .catalog import RESOURCES
from .database import dumps, unpack
from .extended import ExtendedWorkflows
from .security import ErpError, now, require
from .service import number, whole


def total_known(rows, key):
    return sum((Decimal(str(r[key])) for r in rows), Decimal(0)) if rows and all(r.get(key) is not None for r in rows) else None


class Queries(ExtendedWorkflows):
    def coverage_for(self, c, resource, store_id=None, warehouse_id=None, sku=None):
        rows = [json.loads(r['data']) for r in c.execute(select(self.db.coverage)).mappings()]
        matches = [r for r in rows if r.get('resource') == resource and r.get('store_id') == store_id
                   and r.get('warehouse_id') == warehouse_id and r.get('sku') == sku]
        return matches[-1] if matches else None

    def balances(self, c, actor, q):
        result = self.list(c, 'inventory', q, actor)
        for r in result['items']:
            r['unavailable_other'] = r.get('unavailable_other')
            r['defective'] = r.get('defective')
            r['quality_status'] = 'known' if r['defective'] is not None else 'unknown'
        return result

    def aging(self, c, actor, q):
        rows = self.filter([r for r in self.all(c, 'inventory') if self.visible(c, 'inventory', r, actor)], {k:v for k,v in q.items() if k != 'bucket'})
        ledger = self.db.tables['stock_ledger']
        ledger_rows = [unpack(r) for r in c.execute(select(ledger)).mappings()]
        buckets = ['0–30', '31–60', '61–90', '91–180', '181–365', '>365', '待核对']
        for r in rows:
            entries = [l for l in ledger_rows if l['inventory_id'] == r['id']]
            first = next((l for l in entries if l.get('delta_quantity', 0) > 0), None)
            age, reason = None, '缺少真实入库流水'
            if first and first.get('created_at'):
                age = (datetime.now(timezone.utc)-datetime.fromisoformat(first['created_at'].replace('Z', '+00:00'))).days
                if entries[-1]['after_quantity'] == r.get('quantity'):
                    reason = None
                else:
                    reason = '库存与流水不一致'
                    age = None
            bucket = '待核对' if age is None else buckets[0 if age <= 30 else 1 if age <= 60 else 2 if age <= 90 else 3 if age <= 180 else 4 if age <= 365 else 5]
            r.update(age_days=age, bucket=bucket, reason=reason, entry_time=first.get('created_at') if first else None,
                ageDays=age, ageSource='STOCK_LEDGER' if reason is None else None)
        if q.get('bucket'):
            rows = [r for r in rows if r['bucket'] == q['bucket']]
        if q.get('inventory_id'):
            matched = [r for r in rows if r['id'] == int(q['inventory_id'])]
            require(matched, '库存批次不存在', 'NOT_FOUND', 404)
            entries = [r for r in ledger_rows if r['inventory_id'] == int(q['inventory_id'])]
            return {**matched[0], 'ledger': entries, 'ledger_total': len(entries), 'ledger_offset': 0}
        summaries = []
        for bucket in buckets:
            group = [r for r in rows if r['bucket'] == bucket]
            summaries.append({'bucket': bucket, 'quantity': total_known(group, 'quantity'), 'available': total_known(group, 'available'),
                'known_quantity': sum(r['quantity'] for r in group if r.get('quantity') is not None),
                'known_available': sum(r['available'] for r in group if r.get('available') is not None),
                'unknown_quantity_batches': sum(r.get('quantity') is None for r in group),
                'unknown_available_batches': sum(r.get('available') is None for r in group)})
        offset, limit = int(q.get('offset', 0)), int(q.get('limit', 100))
        return {'items': rows[offset:offset+limit], 'total': len(rows), 'limit': limit, 'offset': offset,
            'as_of': now(), 'summary': summaries, 'quantity': total_known(rows, 'quantity'),
            'known_quantity': sum(r['quantity'] for r in rows if r.get('quantity') is not None),
            'unknown_quantity_batches': sum(r.get('quantity') is None for r in rows)}

    def dashboard(self, c, actor):
        orders = [r for r in self.all(c, 'sales-orders') if self.visible(c, 'sales-orders', r, actor)]
        inv = [r for r in self.all(c, 'inventory') if self.visible(c, 'inventory', r, actor)]
        approvals = [r for r in self.all(c, 'approvals') if r.get('status_text') == '审批中'] if actor.get('scope') is None else []
        products = self.all(c, 'products')
        return {'cards': {'period': now()[:7], 'sales_amount': None,
            'pending_sales': sum(r.get('status_text') in {'待发货', '待审核'} for r in orders),
            'inventory_local_available': total_known(inv, 'available'), 'sku_count': len(products),
            'urgent_replenishment': sum(r.get('urgency') in {'P0', 'P1'} for r in self.all(c, 'replenishment')),
            'pending_approvals': len(approvals), 'inventory_value_cny': None,
            'pending_purchase': sum(r.get('status_text') == '待提交' for r in self.all(c, 'purchase-orders')),
            'shipping_quantity': total_known(self.all(c, 'shipping-plans'), 'quantity')},
            'trend': [], 'alerts': [r for r in inv if r.get('available') is not None and r['available'] < 100],
            'dataStatus': 'EMPTY' if not products else 'USER_MAINTAINED', 'capturedAt': now()}

    def voices(self, c, actor, q):
        kind = q.get('kind', 'reviews')
        require(kind in {'reviews', 'feedback'}, '评价类型非法', status=400)
        t = self.db.tables['product_reviews' if kind == 'reviews' else 'seller_feedback']
        rows = [unpack(r) for r in c.execute(select(t)).mappings()]
        rows = [r for r in rows if self.visible(c, 'customer-voice', r, actor)]
        rows = self.filter(rows, {k: v for k, v in q.items() if k not in {'visibility', 'kind'}})
        if q.get('visibility', 'active') != 'all':
            rows = [r for r in rows if r.get('visibility') != 'deleted']
        ratings = [r['rating'] for r in rows if r.get('rating') is not None]
        listings = {r['id']: r for r in self.all(c, 'listings')}
        orders = {r['id']: r for r in self.all(c, 'sales-orders')}
        for r in rows:
            listing, order = listings.get(r.get('listing_id')), orders.get(r.get('order_id'))
            if not r.get('sku') and listing and listing.get('store_id') == r.get('store_id'):
                r['sku'] = listing.get('sku')
            if not r.get('sku') and order and order.get('store_id') == r.get('store_id') and len(order.get('item_list') or []) == 1:
                r['sku'] = order['item_list'][0]['sku']
            r.update(body=r.get('body') or '', handling_status='unhandled', version=0,
                     store_name=next((s['store_name'] for s in self.all(c, 'store-authorizations') if s['id'] == r.get('store_id')), None),
                     related_no=r.get('listing_id', r.get('order_id')))
        off, limit = int(q.get('offset', 0)), int(q.get('limit', 50))
        return {'items': rows[off:off+limit], 'total': len(rows), 'limit': limit, 'offset': off, 'summary': {
            'count': len(rows), 'average_rating': sum(ratings)/len(ratings) if ratings else None,
            'low_rating_count': sum(r <= 2 for r in ratings), 'low_rating_ratio': sum(r <= 2 for r in ratings)/len(ratings) if ratings else None,
            'distribution': {str(i): ratings.count(i) for i in range(1, 6)}}}

    def open_supply(self, c, actor, q):
        sid = int(q['store_id']) if q.get('store_id') else None
        wid = int(q['warehouse_id']) if q.get('warehouse_id') else None
        sku = q.get('sku')
        coverage = self.coverage_for(c, 'open-supply', sid, wid, sku)
        rows = []
        for po in self.all(c, 'purchase-orders'):
            if po.get('status_text') not in {'待下单', '待到货', '部分入库'} or not self.visible(c, 'purchase-orders', po, actor):
                continue
            for n, item in enumerate(po.get('item_list') or []):
                if sku and item['sku'] != sku:
                    continue
                store_id = item.get('store_id', po.get('store_id'))
                warehouse_id = item.get('warehouse_id', po.get('warehouse_id'))
                if sid is not None and store_id != sid or wid is not None and warehouse_id != wid:
                    continue
                received = []
                for inbound in self.exact(c, 'inbound-orders', 'purchase_order_sn', po['order_sn']):
                    received += [i for i in inbound.get('item_list') or [] if i.get('sku') == item['sku']]
                pending = whole(item.get('quantity'))-sum(whole(i.get('quantity')) for i in received)
                rows.append({'id': str(po['id'])+':'+str(n), 'purchase_id': po['id'], 'sku': item['sku'],
                    'store_id': store_id, 'warehouse_id': warehouse_id, 'pending_qty': pending,
                    'eta': item.get('planned_arrival', po.get('planned_arrival')), 'status': po['status_text'],
                    'scope': 'STORE' if store_id is not None else 'TENANT_SHARED'})
        complete = coverage is not None and coverage.get('complete') is True
        return {'items': rows, 'total': len(rows), 'coverage': 'COMPLETE' if complete else 'UNKNOWN',
            'pending_qty': sum(r['pending_qty'] for r in rows) if complete else None,
            'reason': None if complete else '尚未人工确认该店仓SKU的供应录入完整性', 'evidence': coverage}

    def append_version(self, c, actor, resource, body):
        identity = {'supplier-quotes': ['quote_no'], 'exchange-rates': ['base_currency', 'quote_currency', 'effective_date'],
            'service-templates': ['template_no'], 'sales-targets': ['target_no'], 'sales-policies': ['kind', 'policy_no']}[resource]
        matches = [r for r in self.all(c, resource) if all(r.get(k) == body.get(k) for k in identity)]
        latest = max(matches, key=lambda r: r['version']) if matches else None
        require(body.get('expected_version') == (latest['version'] if latest else 0), '版本冲突')
        data = {k: v for k, v in body.items() if k != 'expected_version'}
        data.update(version=(latest['version']+1 if latest else 1), actor=actor['username'])
        if resource == 'supplier-quotes':
            supplier = self.exact(c, 'suppliers', 'supplier_code', body.get('supplier_code'))
            product = self.exact(c, 'products', 'sku', body.get('sku'))
            require(len(supplier) == len(product) == 1, '供应商或商品不存在')
            for k in ['unit_price', 'minimum_quantity', 'lead_days']:
                number(body.get(k), k)
            require(not latest or latest['supplier_code'] == body['supplier_code'] and latest['sku'] == body['sku'], '报价不能更换供应商或SKU')
            data.update(supplier_id=supplier[0]['id'], supplier_name=supplier[0]['name'], product_id=product[0]['id'], product_name=product[0]['name'])
        elif resource == 'exchange-rates':
            require(body.get('effective_date', '') > now()[:10], '新汇率生效日期必须晚于今天')
            number(body.get('rate'), '汇率', True)
        elif resource == 'service-templates':
            allowed = {'order_sn', 'platform_order_sn', 'buyer', 'sku', 'tracking_no', 'carrier', 'amount', 'currency', 'store_name', 'country'}
            names = set(re.findall(r'\{\{\s*(\w+)\s*\}\}', body.get('subject_template', '')+body.get('body_template', '')))
            require(names <= allowed, '存在未授权模板变量')
            data['variable_names'] = sorted(names)
        elif resource == 'sales-targets':
            shop = self.get(c, 'store-authorizations', body['store_id'], actor)
            data.update({k: shop.get(k) for k in ['platform', 'store_name', 'site']})
            data['target_cents'] = whole(number(body.get('target_amount'), '目标金额')*100)
        elif resource == 'sales-policies':
            require(body.get('kind') in {'rule', 'promotion'} and type(body.get('enabled')) is bool, '策略类型及启用状态须明确')
            whole(body.get('priority'), '优先级')
            require(body.get('policy_no') and body.get('name') and isinstance(body.get('definition'), dict), '策略编号、名称及规则必填')
            definition = body['definition']
            if body['kind'] == 'rule':
                require(definition.get('action_type') in {'tag', 'review_queue'} and definition.get('action_value'), '规则建议动作不正确')
                conditions = definition.get('conditions')
                require(isinstance(conditions, list) and 1 <= len(conditions) <= 20, '规则需要1至20个条件')
                for condition in conditions:
                    require(condition.get('field') in {'platform','store_name','site','country','status_text','payment_status','currency','amount','shipping_warehouse','sku'}
                        and condition.get('operator') in {'eq','in','gte','lte'} and condition.get('value') is not None, '规则条件非法')
            else:
                self.get(c, 'store-authorizations', definition['store_id'], actor)
                require(definition.get('eligible_skus') and definition.get('currency') and definition.get('discount_type') in {'fixed', 'percent'}, '促销范围及计价方式须明确')
                for sku in definition['eligible_skus']:
                    require(len(self.exact(c, 'products', 'sku', sku)) == 1, '促销SKU不存在')
                number(definition.get('discount_value'), '优惠值')
                number(definition.get('minimum_eligible_amount'), '金额门槛')
                require(definition.get('valid_from') and definition.get('valid_to') and definition['valid_from'] <= definition['valid_to'], '促销日期不正确')
        return self.create(c, resource, data, actor, internal=True)

    def policy_trial(self, c, actor, body):
        order = self.get(c, 'sales-orders', body['order_id'], actor)
        policies = self.all(c, 'sales-policies')
        latest = [r for r in policies if not any(o['kind'] == r['kind'] and o['policy_no'] == r['policy_no'] and o['version'] > r['version'] for o in policies)]
        if body.get('kind') == 'promotion':
            policy = self.get(c, 'sales-policies', body['policy_id'], actor)
            require(policy['kind'] == 'promotion', '策略不是促销')
            d = policy['definition']
            original = number(order.get('amount'), '原订单金额')
            eligible = sum((number(i.get('quantity'))*number(i.get('unit_price'), '原明细单价') for i in order.get('item_list') or [] if i.get('sku') in d['eligible_skus']), Decimal(0))
            require(body.get('trial_date'), '试算日期须明确')
            checks = {'enabled': policy.get('enabled') is True or policy.get('enabled') == 1,
                'store': order.get('store_id') == d['store_id'], 'currency': order.get('currency') == d['currency'],
                'date': d['valid_from'] <= body['trial_date'] <= d['valid_to'],
                'threshold': eligible >= number(d.get('minimum_eligible_amount')) and eligible > 0}
            applied = all(checks.values())
            discount = min(eligible, number(d['discount_value']) if d['discount_type'] == 'fixed' else eligible*number(d['discount_value'])/100) if applied else Decimal(0)
            return {'order_id': order['id'], 'version': policy['version'], 'currency': d['currency'], 'applied': applied,
                'checks': checks, 'original_amount': str(original), 'eligible_amount': str(eligible), 'discount_amount': str(discount),
                'trial_total': str(original-discount), 'persisted': False}
        rules = []
        for r in sorted((p for p in latest if p['kind'] == 'rule' and p.get('enabled')), key=lambda x: (x['priority'], x['id'])):
            conditions = []
            for cond in r['definition']['conditions']:
                actual = [i.get('sku') for i in order.get('item_list') or []] if cond['field'] == 'sku' else order.get(cond['field'])
                op, expected = cond['operator'], cond['value']
                if actual is None:
                    matched = False
                elif op == 'eq':
                    matched = expected in actual if isinstance(actual, list) else str(actual) == str(expected)
                elif op == 'in':
                    require(isinstance(expected, list), 'in条件须为数组')
                    matched = any(v in expected for v in actual) if isinstance(actual, list) else actual in expected
                else:
                    actual_num, expected_num = number(actual, '规则原值'), number(expected, '规则条件值')
                    matched = actual_num >= expected_num if op == 'gte' else actual_num <= expected_num
                conditions.append({**cond, 'actual': actual, 'matched': matched})
            rules.append({**r, **r['definition'], 'conditions': conditions, 'matched': all(v['matched'] for v in conditions)})
        return {'order_id': order['id'], 'rules': rules, 'winner': next((r for r in rules if r['matched']), None), 'persisted': False}

    def invoices(self, c, actor, rid, action, body):
        if rid is None:
            resource = body.get('source_resource')
            require(resource in {'purchase-orders', 'sales-orders'}, '发票仅可关联采购或销售原单')
            source = self.get(c, resource, body['source_id'], actor)
            require(source.get('item_list') and source.get('amount') is not None, '原单明细或金额未知')
            require(not [r for r in self.all(c, 'commercial-invoices') if r.get('source_resource') == resource
                        and r.get('source_id') == source['id'] and r.get('status') != 'void'], '原单已有有效发票')
            require(sum(number(i.get('quantity'))*number(i.get('unit_price')) for i in source['item_list']) == number(source['amount']), '原单金额与明细不一致')
            row = self.create(c, 'commercial-invoices', {**body, 'source_order_no': source['order_sn'],
                'currency': source.get('purchase_currency', source.get('currency')), 'amount': source['amount'],
                'item_list': source['item_list'], 'source_sha256': hashlib.sha256(dumps(source).encode()).hexdigest(),
                'source_snapshot': source, 'direction': 'purchase' if resource == 'purchase-orders' else 'sales',
                'counterparty_name': source.get('supplier_name', source.get('buyer')), 'version': 1, 'status': 'draft', 'events': []}, actor, internal=True)
            return {'invoice': row, **row}
        row = self.get(c, 'commercial-invoices', rid, actor)
        require(body.get('expected_version') == row['version'], '发票版本冲突')
        if action == 'edit':
            require(row['status'] == 'draft', '只可修改发票草稿')
            changes = {k: v for k, v in body.items() if k in {'invoice_no', 'issue_date'}}
        elif action == 'confirm':
            require(row['status'] == 'draft', '只可确认发票草稿')
            source = self.get(c, row['source_resource'], row['source_id'], actor)
            require(source == row['source_snapshot'], '原单已变化，请重新登记发票')
            changes = {'status': 'confirmed', 'confirmed_at': now()}
        elif action == 'void':
            require(body.get('reason'), '发票作废原因必填')
            changes = {'status': 'void', 'void_reason': body['reason'], 'voided_at': now()}
        else:
            raise ErpError('ACTION_NOT_SUPPORTED', '发票动作不存在', 404)
        changes['version'] = row['version']+1
        row = self.change(c, 'commercial-invoices', rid, changes, actor, internal=True)
        return {'invoice': row, **row}
