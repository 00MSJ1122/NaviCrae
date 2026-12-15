import copy
import hashlib
import json
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from sqlalchemy import delete, func, insert, select, update
from jsonschema import Draft202012Validator
from .catalog import CATALOG, EXTRA_RESOURCES, JSON_FIELDS, READONLY, RESOURCES, WORKFLOW_FIELDS, validation_schema, write_schema
from .database import dumps, pack, unpack
from .security import ErpError, now, require

KEYS = {'products': 'sku', 'purchase-orders': 'order_sn', 'sales-orders': 'order_sn',
        'inbound-orders': 'order_sn', 'outbound-orders': 'order_sn', 'replenishment': 'recommendation_no',
        'shipping-plans': 'plan_no', 'fba-delivery-orders': 'delivery_order_no', 'shipments': 'shipment_id',
        'supplier-deliveries': 'delivery_no', 'suppliers': 'supplier_code', 'warehouses': 'warehouse_code',
        'customer-tickets': 'ticket_no', 'store-authorizations': 'store_name', 'stock-counts': 'count_no',
        'sales-returns': 'return_no', 'finance': 'reference_no', 'commercial-invoices': 'invoice_no'}
INITIAL = {'purchase-orders': {'status_text': '待提交', 'payment_status': '未付款'},
           'sales-orders': {'status_text': '待支付', 'payment_status': '待支付', 'fulfillment_status': '待发货', 'refund_status': '无退款'},
           'inbound-orders': {'status_text': '待入库'}, 'outbound-orders': {'status_text': '待拣货'},
           'shipping-plans': {'status_text': '待提交', 'approval_status': '未提交'},
           'supplier-deliveries': {'status_text': '未收货', 'qc_status': '待检'},
           'fba-delivery-orders': {'status_text': '待配货'}, 'stock-counts': {'state': 'draft'},
           'sales-returns': {'state': 'draft'}, 'purchase-amendments': {'state': 'draft'}}
EXTENSIONS = {'store_id', 'store_name', 'warehouse_id', 'warehouse_name', 'time_zone', 'currency', 'cost_currency', 'unit',
              'reserved', 'frozen', 'defective', 'unavailable_other', 'bucket_semantics',
              'store_ids', 'warehouse_ids', 'period_start', 'period_end', 'proof', 'source_reference',
              'business_date', 'tracking_events', 'promised_at', 'allocated_at', 'matured_at',
              'opening_quantity', 'closing_quantity', 'lost_quantity', 'review_count', 'complaint_count',
              'cost_currency', 'inventory_scope', 'buyer_username', 'safety_days', 'target_days',
              'tax_rate', 'freight', 'other_fee', 'replenishment_window_days', 'actual_received_at'}


def number(value, label='数量', positive=False):
    require(value is not None and value != '' and not isinstance(value, bool), label+'未知，请人工补齐')
    try:
        n = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ErpError('INVALID_NUMBER', label+'必须为数字') from None
    require(n.is_finite() and (n > 0 if positive else n >= 0), label+'必须是有效非负数')
    return n


def whole(value, label='数量', positive=False):
    n = number(value, label, positive)
    require(n == n.to_integral_value(), label+'必须为整数')
    return int(n)


class Service:
    def __init__(self, db):
        self.db = db

    def table(self, resource):
        require(resource in RESOURCES, '资源不存在', 'NOT_FOUND', 404)
        return self.db.tables[RESOURCES[resource]]

    def all(self, c, resource):
        t = self.table(resource)
        rows = [unpack(r) for r in c.execute(select(t)).mappings()]
        metas = {r['record_key']: r for r in c.execute(select(self.db.records).where(
            self.db.records.c.resource == resource)).mappings()}
        latest_ledger = {}
        observed_at = now()
        if resource == 'inventory':
            ledger = self.db.tables['stock_ledger']
            latest_ledger = dict(c.execute(select(ledger.c.inventory_id, func.max(ledger.c.id)).group_by(ledger.c.inventory_id)).all())
        for row in rows:
            m = metas.get(str(row.get('id', row.get('_local_id'))))
            row.update(json.loads(m['data']) if m else {})
            row['_version'] = m['revision'] if m else 1
            if resource == 'inventory':
                row.update(revision=row['_version'], ledger_version=latest_ledger.get(row['id'], 0), as_of=observed_at)
            if resource == 'agent-facts' and row.get('blocked') is not None:
                row['blocked'] = bool(row['blocked'])
        return rows

    def get(self, c, resource, rid, actor=None):
        t = self.table(resource)
        pk = t.c.get('id') if 'id' in t.c else list(t.primary_key.columns)[0]
        row = c.execute(select(t).where(pk == rid)).mappings().first()
        require(row is not None, '记录不存在', 'NOT_FOUND', 404)
        data = unpack(row)
        m = c.execute(select(self.db.records).where(self.db.records.c.resource == resource,
            self.db.records.c.record_key == str(rid))).mappings().first()
        data.update(json.loads(m['data']) if m else {})
        data['_version'] = m['revision'] if m else 1
        if resource == 'inventory':
            ledger = self.db.tables['stock_ledger']
            latest = c.execute(select(ledger.c.id).where(ledger.c.inventory_id == rid).order_by(ledger.c.id.desc()).limit(1)).first()
            data['revision'] = data['_version']
            data['ledger_version'] = latest[0] if latest else 0
            data['as_of'] = now()
        if resource == 'agent-facts' and data.get('blocked') is not None:
            data['blocked'] = bool(data['blocked'])
        if actor:
            require(self.visible(c, resource, data, actor), '单据不在授权店铺或仓库范围内', 'SCOPE_DENIED', 403)
        return data

    def exact(self, c, resource, key, value):
        return [x for x in self.all(c, resource) if x.get(key) == value]

    def visible(self, c, resource, row, actor):
        scope = actor.get('scope')
        if scope is None:
            return True
        sid, wid = row.get('store_id'), row.get('wid', row.get('warehouse_id'))
        if resource == 'store-authorizations':
            sid = row.get('id')
        if resource == 'warehouses':
            wid = row.get('id')
        if sid is None and row.get('store_name'):
            shops = self.exact(c, 'store-authorizations', 'store_name', row['store_name'])
            sid = shops[0]['id'] if len(shops) == 1 else None
        if wid is None and row.get('warehouse_name'):
            wh = self.exact(c, 'warehouses', 'name', row['warehouse_name'])
            wid = wh[0]['id'] if len(wh) == 1 else None
        if resource in {'products', 'suppliers'}:
            return True
        if sid is None and wid is None:
            return False
        return (sid is None or sid in scope.get('shops', [])) and (wid is None or wid in scope.get('warehouses', []))

    def list(self, c, resource, query, actor):
        # Agent acquisition reads this large native fact table in bounded pages.
        # Scoped or filtered reads retain the common visibility/filter path below.
        if resource == 'agent-facts' and actor.get('scope') is None and set(query) <= {'limit', 'offset'}:
            limit, offset = int(query.get('limit', 100)), int(query.get('offset', 0))
            require(1 <= limit <= 5000 and offset >= 0, '分页范围非法', status=400)
            table = self.table(resource)
            rows = [unpack(r) for r in c.execute(select(table).order_by(table.c.id.desc()).offset(offset).limit(limit)).mappings()]
            keys = [str(r['id']) for r in rows]
            metas = {r['record_key']: r for r in c.execute(select(self.db.records).where(
                self.db.records.c.resource == resource, self.db.records.c.record_key.in_(keys))).mappings()} if keys else {}
            for row in rows:
                meta = metas.get(str(row['id']))
                row.update(json.loads(meta['data']) if meta else {})
                row['_version'] = meta['revision'] if meta else 1
                if row.get('blocked') is not None:
                    row['blocked'] = bool(row['blocked'])
            return {'items': rows, 'total': c.scalar(select(func.count()).select_from(table)), 'limit': limit, 'offset': offset}
        rows = [r for r in self.all(c, resource) if self.visible(c, resource, r, actor)]
        rows = self.filter(rows, query)
        try:
            limit, offset = int(query.get('limit', 100)), int(query.get('offset', 0))
        except (ValueError, TypeError):
            raise ErpError('INVALID_PAGINATION', '分页参数必须为整数') from None
        require(1 <= limit <= 5000 and offset >= 0, '分页范围非法', status=400)
        rows.sort(key=lambda x: x.get('id', 0), reverse=True)
        return {'items': rows[offset:offset+limit], 'total': len(rows), 'limit': limit, 'offset': offset}

    def filter(self, rows, q):
        field, search = q.get('field'), q.get('q')
        if q.get('match') == 'exact' and field and field != 'all':
            require(search is not None or field in q, '精确查询需要字段和值', status=400)
            search = q.get(field, search)
            rows = [r for r in rows if str(r.get(field)) == str(search)]
        elif search:
            rows = [r for r in rows if str(search).lower() in str(r.get(field, '') if field and field != 'all' else r).lower()]
        skip = {'limit', 'offset', 'q', 'field', 'match', 'date_from', 'date_to', 'inventory_scope', 'workspace',
                'history', 'group', 'order_id', 'ids', 'status', 'inventory_id', 'warehouse_id',
                'view', 'date', 'ledger_offset', 'orders_offset', 'target_id', 'visibility'}
        for key, val in q.items():
            if key not in skip and val != '':
                rows = [r for r in rows if str(r.get(key)) == str(val)]
        if q.get('ids'):
            ids = {str(x) for x in str(q['ids']).split(',')}
            rows = [r for r in rows if str(r.get('id')) in ids]
        if q.get('order_id') is not None:
            rows = [r for r in rows if str(r.get('order_id')) == str(q['order_id'])]
        if q.get('warehouse_id') is not None:
            rows = [r for r in rows if str(r.get('wid', r.get('warehouse_id'))) == str(q['warehouse_id'])]
        if q.get('status'):
            rows = [r for r in rows if q['status'] in {r.get('status_text'), r.get('status'), r.get('state')}]
        for key, compare in [('date_from', lambda a, b: a >= b), ('date_to', lambda a, b: a[:10] <= b[:10])]:
            if q.get(key):
                rows = [r for r in rows if (d := r.get('order_time') or r.get('create_time') or r.get('created_at'))
                        and compare(str(d), q[key])]
        return rows

    def validate(self, resource, data, local=False):
        schema = validation_schema(write_schema(resource))
        clean = copy.deepcopy(data)
        def coerce(value, field):
            types = field.get('type', [])
            types = [types] if isinstance(types, str) else types
            if isinstance(value, str) and value.strip() and ('number' in types or 'integer' in types):
                return float(number(value)) if 'number' in types else whole(value)
            if isinstance(value, dict):
                return {k: coerce(v, field.get('properties', {}).get(k, {})) for k, v in value.items()}
            if isinstance(value, list):
                return [coerce(v, field.get('items', {})) for v in value]
            return value
        clean = coerce(clean, schema)
        to_check = {k: v for k, v in clean.items() if not local or k not in EXTENSIONS or k in schema.get('properties', {})}
        if schema:
            if local and clean and not to_check:
                schema.pop('minProperties', None)
            errors = sorted(Draft202012Validator(schema).iter_errors(to_check), key=lambda x: str(x.path))
            if errors:
                e = errors[0]
                raise ErpError('INVALID_FIELDS', '/'.join(map(str, e.path))+': '+e.message)
        allowed = set(self.table(resource).c.keys()) | (EXTENSIONS if local else set()) | set(schema.get('properties', {}))
        require(set(clean) <= allowed, '存在未知字段: '+','.join(sorted(set(clean)-allowed)), status=400)
        require(not set(clean) & READONLY, '不能直接修改系统字段', status=400)
        return clean

    def references(self, c, resource, data):
        if resource in {"transport-events", "order-allocations", "delivery-events", "quality-cohorts"}:
            from datetime import datetime
            require(all(data.get(k) is not None and data[k] != "" for k in EXTRA_RESOURCES[resource]["required"]), "工作空间字段及依据不可为空")
            if resource == "quality-cohorts":
                start, end, mature = (datetime.fromisoformat(str(data[k]).replace("Z", "+00:00")) for k in ("period_from", "period_to", "mature_at"))
                require(all(t.tzinfo is not None for t in (start, end, mature)) and start < end <= mature, "统计期间及成熟时点不正确")
                require(0 <= whole(data["quality_complaints"]) <= whole(data["matured_orders"], positive=True), "质量客诉数不能超过成熟订单数")
            else:
                parent_resource = "purchase-orders" if resource == "transport-events" else "sales-orders"
                parent = self.get(c, parent_resource, data["purchase_id" if resource == "transport-events" else "order_id"])
                require(parent.get("store_id") == data["store_id"] and any(i.get("sku") == data["sku"] for i in parent.get("item_list") or []), "关联原单的店铺或商品不一致")
                if resource == "delivery-events":
                    batches = [b for b in parent.get("shipments") or [] if b.get("outbound_id") == data["outbound_id"] and b.get("reference") == data["reference"] and b.get("tracking_no") == data["tracking_no"]]
                    require(len(batches) == 1 and any(i.get("sku") == data["sku"] and whole(data["quantity"]) <= whole(i.get("quantity")) for i in batches[0].get("items") or []), "物流事件必须关联实际客户发货批次")
        refs = [('wid', 'warehouses', 'id'), ('warehouse_id', 'warehouses', 'id'),
                ('warehouse_name', 'warehouses', 'name'), ('to_warehouse_name', 'warehouses', 'name'),
                ('shipping_warehouse', 'warehouses', 'name'), ('product_id', 'products', 'id'),
                ('sku', 'products', 'sku'), ('store_id', 'store-authorizations', 'id'),
                ('store_name', 'store-authorizations', 'store_name'), ('supplier_id', 'suppliers', 'id'),
                ('supplier_name', 'suppliers', 'name'), ('purchase_order_sn', 'purchase-orders', 'order_sn'),
                ('source_plan_no', 'replenishment', 'recommendation_no'), ('order_id', 'sales-orders', 'id')]
        for field, target, key in refs:
            if resource == target or field not in data or data[field] in (None, ''):
                continue
            match = self.exact(c, target, key, data[field])
            require(len(match) == 1, field+'必须准确关联已有'+target)
        for aid, aname, target in [('wid', 'warehouse_name', 'warehouses'), ('warehouse_id', 'warehouse_name', 'warehouses'),
                                    ('store_id', 'store_name', 'store-authorizations'), ('supplier_id', 'supplier_name', 'suppliers')]:
            if data.get(aid) and data.get(aname):
                ref = self.get(c, target, data[aid])
                key = 'store_name' if target == 'store-authorizations' else 'name'
                require(ref[key] == data[aname], aid+'与'+aname+'不一致')
        for item in data.get('item_list') or []:
            require(isinstance(item, dict) and item.get('sku'), '每条商品明细需要 SKU')
            require(len(self.exact(c, 'products', 'sku', item['sku'])) == 1, '明细 SKU 不存在')
            if item.get('quantity') is not None:
                whole(item['quantity'], '明细数量')
            for field in ('quantity', 'unit_price', 'available_qty', 'defective_qty', 'received_qty', 'shipped_qty'):
                if item.get(field) is not None:
                    number(item[field], field)
        if data.get('item_list'):
            require(len({i['sku'] for i in data['item_list']}) == len(data['item_list']), '同一单据SKU重复，请合并明细数量')
        if resource == 'inventory':
            for key in ('quantity', 'available', 'reserved', 'frozen', 'defective', 'unavailable_other'):
                if data.get(key) is not None:
                    whole(data[key], key)
            if data.get('quantity') is not None and data.get('available') is not None:
                require(data['available'] <= data['quantity'], '可用库存不能大于总库存')

    def create(self, c, resource, body, actor, internal=False, local=False):
        require(internal or resource not in {'approvals', 'audit-logs'}, '审批和审计记录只能由业务流程生成')
        data = copy.deepcopy(body) if internal else self.validate(resource, body, True)
        if resource in EXTRA_RESOURCES:
            require(all(data.get(k) is not None and data[k] != '' for k in EXTRA_RESOURCES[resource]['required']), '补充资料的范围、依据及必填字段必须明确')
        if not internal:
            for key in WORKFLOW_FIELDS.get(resource, set()):
                if key in data:
                    require(data[key] == INITIAL.get(resource, {}).get(key), key+'由业务流程维护')
            self.references(c, resource, data)
        key = KEYS.get(resource)
        if key:
            require(data.get(key), key+'必填', status=400)
            require(not self.exact(c, resource, key, data[key]), key+' 已存在', 'UNIQUE_CONFLICT')
        data = {**INITIAL.get(resource, {}), **data}
        if resource == 'shipping-plans':
            data['fba_workflow'] = {'managed': True, 'state': 'draft', 'allocation': {'state': 'unallocated'}}
        data.setdefault('tenant_id', actor.get('tenant_id', 1))
        data.setdefault('created_at', now())
        data.setdefault('updated_at', now())
        self._assert_write_scope(c, resource, data, actor, internal)
        t = self.table(resource)
        native = {k: pack(v) for k, v in data.items() if k in t.c}
        rid = c.execute(insert(t).values(**native)).inserted_primary_key[0]
        if rid is None:
            rid = native.get('id')
        extension = {k: v for k, v in data.items() if k not in t.c}
        c.execute(insert(self.db.records).values(resource=resource, record_key=str(rid), revision=1, data=dumps(extension)))
        if not internal:
            self.audit(c, actor, 'POST', '/api/v1/'+resource, {'id': rid})
        return self.get(c, resource, rid)

    def _assert_write_scope(self, c, resource, data, actor, internal):
        if not internal:
            require(self.visible(c, resource, data, actor), '写入超出授权店铺或仓库范围', 'SCOPE_DENIED', 403)

    def change(self, c, resource, rid, body, actor, internal=False, local=False):
        old = self.get(c, resource, rid, actor if not internal else None)
        data = copy.deepcopy(body) if internal else self.validate(resource, body, True)
        if not internal:
            require(resource not in {'approvals', 'audit-logs'}, '审批和审计记录只能由业务流程维护')
            if resource == 'purchase-orders' and old.get('status_text') not in {'待提交', '已驳回'}:
                require(set(data) <= {'remark', 'payment_plan', 'planned_arrival', 'logistics_provider', 'tracking_no'}, '采购审批后核心字段已锁定，须通过采购变更')
            require(not (set(data) & WORKFLOW_FIELDS.get(resource, set())), '流程字段禁止直接修改')
            require(old.get('status_text') not in {'已入库', '已出库', '运输中', '已签收'}, '已执行单据不能直接修改')
            if resource == 'inventory':
                require(not any(r.get('warehouse_id') == old.get('wid') and r.get('state') in {'draft', 'submitted', 'approved', 'rejected'} for r in self.all(c, 'stock-counts')), '仓库存在活动盘点，库存编辑已锁定')
                docs = self.table('stock/ledger') if 'stock/ledger' in RESOURCES else self.db.tables['stock_ledger']
                require(not c.execute(select(docs).where(docs.c.inventory_id == rid)).first(), '已有库存流水的批次须通过业务单据调整')
            self.references(c, resource, {**old, **data})
            key = KEYS.get(resource)
            if key and key in data:
                require(not any(r['id'] != rid for r in self.exact(c, resource, key, data[key])), '业务编号已存在', 'UNIQUE_CONFLICT')
        self._assert_write_scope(c, resource, {**old, **data}, actor, internal)
        t = self.table(resource)
        data['updated_at'] = now()
        native = {k: pack(v) for k, v in data.items() if k in t.c}
        if native:
            c.execute(update(t).where(t.c.id == rid).values(**native))
        meta = c.execute(select(self.db.records).where(self.db.records.c.resource == resource,
                    self.db.records.c.record_key == str(rid))).mappings().first()
        extra = json.loads(meta['data']) if meta else {}
        extra.update({k: v for k, v in data.items() if k not in t.c})
        if meta:
            c.execute(update(self.db.records).where(self.db.records.c.resource == resource,
                self.db.records.c.record_key == str(rid)).values(revision=meta['revision']+1, data=dumps(extra)))
        else:
            c.execute(insert(self.db.records).values(resource=resource, record_key=str(rid), revision=2, data=dumps(extra)))
        if not internal:
            self.audit(c, actor, 'PUT', '/api/v1/'+resource+'/'+str(rid), {'fields': list(data)})
        return self.get(c, resource, rid)

    def remove(self, c, resource, rid, actor):
        row = self.get(c, resource, rid, actor)
        require(resource not in {'audit-logs', 'approvals', 'finance', 'sales-returns'}, '该资源保留业务凭证，不能删除')
        require(row.get('status_text') not in {'已入库', '已出库', '运输中', '已签收', '待审核', '待到货'}
                and row.get('state', 'draft') in {'draft', 'cancelled'}, '已流转记录不能删除')
        value = row.get(KEYS.get(resource, ''))
        if value is not None:
            for other in RESOURCES:
                if other == resource:
                    continue
                for record in self.all(c, other):
                    require(value not in [v for k, v in record.items() if k in
                        {'sku', 'store_name', 'warehouse_name', 'to_warehouse_name', 'shipping_warehouse',
                         'supplier_name', 'purchase_order_sn', 'source_plan_no', 'plan_no'}], '存在关联单据，不能删除')
                    require(not any(i.get('sku') == value for i in record.get('item_list') or []), '存在关联商品明细')
        c.execute(delete(self.table(resource)).where(self.table(resource).c.id == rid))
        c.execute(delete(self.db.records).where(self.db.records.c.resource == resource, self.db.records.c.record_key == str(rid)))
        self.audit(c, actor, 'DELETE', '/api/v1/'+resource+'/'+str(rid), {'id': rid})
        return {'deleted': True, 'id': rid}

    def audit(self, c, actor, method, path, payload):
        c.execute(insert(self.db.tables['audit_log']).values(method=method, path=path,
            actor=actor['username'], payload=dumps(payload), created_at=now()))

    def idempotent(self, c, actor, path, body, fn):
        request_key = body.get('request_key') or body.get('reference') or body.get('requestKey')
        if not request_key:
            return fn()
        key = hashlib.sha256(dumps([actor['id'], path, request_key]).encode()).hexdigest()
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()
        old = c.execute(select(self.db.keys).where(self.db.keys.c.key_hash == key)).mappings().first()
        if old:
            require(old['request_hash'] == fingerprint, '相同请求编号的内容发生变化', 'IDEMPOTENCY_CONFLICT')
            return json.loads(old['response'])
        result = fn()
        c.execute(insert(self.db.keys).values(key_hash=key, request_hash=fingerprint, response=dumps(result)))
        return result

    def related(self, c, resource, row):
        links = []
        pages = {'products': 'product-management', 'purchase-orders': 'purchase-orders',
                 'supplier-deliveries': 'receiving', 'inbound-orders': 'inbounds',
                 'outbound-orders': 'outbounds', 'sales-orders': 'sales-orders', 'warehouses': 'warehouses',
                 'replenishment': 'purchase-plans', 'suppliers': 'supplier-management', 'shipments': 'fba-shipments',
                 'shipping-plans': 'fba-plans', 'fba-delivery-orders': 'fba-delivery-orders'}
        for field, target, key in [('purchase_order_sn', 'purchase-orders', 'order_sn'),
              ('source_plan_no', 'replenishment', 'recommendation_no'), ('warehouse_name', 'warehouses', 'name'),
              ('supplier_name', 'suppliers', 'name'), ('plan_no', 'shipping-plans', 'plan_no'),
              ('shipment_id', 'shipments', 'shipment_id')]:
            if row.get(field) and target != resource:
                for r in self.exact(c, target, key, row[field]):
                    links.append({'resource': target, 'page': pages[target], 'id': r['id'], 'label': row[field],
                                  'relationship': field, 'record': r})
        skus = {i['sku'] for i in row.get('item_list') or [] if i.get('sku')}
        if row.get('sku'):
            skus.add(row['sku'])
        for sku in skus:
            for r in self.exact(c, 'products', 'sku', sku):
                links.append({'resource': 'products', 'page': 'product-management', 'id': r['id'], 'label': sku,
                              'relationship': '商品', 'record': r})
        if resource == 'supplier-deliveries':
            for r in self.exact(c, 'inbound-orders', 'source_delivery_id', row['id']):
                links.append({'resource': 'inbound-orders', 'page': 'inbounds', 'id': r['id'],
                              'label': r['order_sn'], 'relationship': '收货生成入库', 'record': r})
        return links
