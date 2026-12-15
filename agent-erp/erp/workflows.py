"""Transactional ERP workflows. Physical quantities always require explicit evidence."""
import copy
from decimal import Decimal
from sqlalchemy import insert, select, update
from .database import dumps, unpack
from .security import ErpError, now, require
from .service import Service, number, whole


class Workflows(Service):
    def event(self, c, actor, resource, rid, action, payload):
        self.audit(c, actor, 'POST', '/api/v1/'+resource+'/'+str(rid)+'/'+action, payload)

    def stock_state(self, c, resource, rid):
        row = c.execute(select(self.db.tables['stock_documents']).where(
            self.db.tables['stock_documents'].c.resource == resource,
            self.db.tables['stock_documents'].c.record_id == rid)).mappings().first()
        return row['state'] if row else None

    def set_stock_state(self, c, resource, rid, state):
        t = self.db.tables['stock_documents']
        condition = (t.c.resource == resource) & (t.c.record_id == rid)
        if c.execute(select(t).where(condition)).first():
            c.execute(update(t).where(condition).values(state=state, posted_at=now()))
        else:
            c.execute(insert(t).values(resource=resource, record_id=rid, state=state, posted_at=now()))

    def delta(self, c, actor, inventory, dq, da, resource, rid, order_sn, operation='post', defective=None):
        old = self.get(c, 'inventory', inventory['id'])
        for count in self.all(c, 'stock-counts'):
            require(count.get('warehouse_id') != old.get('wid') or count.get('state') not in {'draft', 'submitted', 'approved', 'rejected'}
                or resource == 'stock-counts' and rid == count['id'], '仓库存在活动盘点，库存操作已锁定')
        q, a = whole(old.get('quantity'), '原总库存'), whole(old.get('available'), '原可用库存')
        require(q+dq >= 0 and a+da >= 0 and a+da <= q+dq, '库存不足或质量分类不一致')
        changes = {'quantity': q+dq, 'available': a+da}
        if operation in {'reserve', 'release'}:
            changes['reserved'] = whole(old.get('reserved'), '原预占库存')-da
            require(changes['reserved'] >= 0, '预占库存证据不一致')
        elif resource == 'fba-delivery-orders' and dq < 0:
            changes['reserved'] = whole(old.get('reserved'), '原预占库存')+dq
            require(changes['reserved'] >= 0, '预占库存不足')
        if defective is not None:
            changes['defective'] = defective
        updated = self.change(c, 'inventory', old['id'], changes, actor, internal=True)
        c.execute(insert(self.db.tables['stock_ledger']).values(resource=resource, record_id=rid,
            order_sn=order_sn, inventory_id=old['id'], sku=old['sku'], warehouse_name=old['warehouse_name'],
            delta_quantity=dq, delta_available=da, before_quantity=q, after_quantity=q+dq,
            before_available=a, after_available=a+da, created_at=now(), operation=operation))
        return updated

    def inbound(self, c, actor, row):
        rid = row['id']
        state = self.stock_state(c, 'inbound-orders', rid)
        require(state != 'reversed', '已冲销单据不能重放')
        if state == 'posted':
            return {'id': rid, 'reused': True}
        require(row.get('status_text') == '待入库', '只有待入库单可过账')
        items = row.get('item_list')
        require(isinstance(items, list) and items, '入库逐行明细未知，请补齐')
        warehouse = self.exact(c, 'warehouses', 'name', row.get('warehouse_name'))
        require(len(warehouse) == 1, '入库仓库不存在')
        require(warehouse[0].get('status_text') != '停用', '入库仓库已停用')
        for item in items:
            qty = whole(item.get('quantity'), '实收入库数量')
            if len(items) == 1:
                good = item.get('available_qty', row.get('available_qty'))
                bad = item.get('defective_qty', row.get('defective_qty'))
            else:
                good, bad = item.get('available_qty'), item.get('defective_qty')
            good, bad = whole(good, '合格入库数量'), whole(bad, '次品入库数量')
            require(good+bad == qty, '合格与次品之和必须等于实际入库量')
            sid = item.get('store_id', row.get('store_id'))
            sname = item.get('store_name', row.get('store_name'))
            # Unallocated tenant supply is distinct from a store's stock.
            inv = self.create(c, 'inventory', {'batch_no': row['order_sn']+'-'+str(item['sku']),
                'wid': warehouse[0]['id'], 'warehouse_name': row['warehouse_name'], 'sku': item['sku'],
                'store_id': sid, 'store_name': sname, 'quantity': 0, 'available': 0,
                'defective': 0, 'reserved': 0, 'frozen': 0, 'unavailable_other': 0,
                'bucket_semantics': 'DISJOINT', 'order_sn': row['order_sn'], 'source_batch_no': row['order_sn']},
                actor, internal=True)
            self.delta(c, actor, inv, qty, good, 'inbound-orders', rid, row['order_sn'], defective=bad)
        self.set_stock_state(c, 'inbound-orders', rid, 'posted')
        self.change(c, 'inbound-orders', rid, {'status_text': '已入库', 'actual_received_at': now()}, actor, internal=True)
        return {'id': rid, 'reused': False}

    def outbound(self, c, actor, row):
        rid = row['id']
        state = self.stock_state(c, 'outbound-orders', rid)
        require(state != 'reversed', '已冲销单据不能重放')
        if state == 'posted':
            return {'id': rid, 'reused': True}
        require(row.get('status_text') in {'待拣货', '拣货中', '待出库'}, '出库状态不允许确认')
        require(row.get('item_list'), '出库逐行明细未知，请补齐')
        for item in row['item_list']:
            qty = whole(item.get('quantity'), '实际出库数量', True)
            candidates = [r for r in self.all(c, 'inventory') if r.get('sku') == item['sku']
                          and r.get('warehouse_name') == row.get('warehouse_name')
                          and (item.get('inventory_id') is None or r['id'] == item['inventory_id'])
                          and (row.get('store_id') is None or r.get('store_id') == row['store_id'])
                          and self.visible(c, 'inventory', r, actor)]
            require(candidates, '无可用库存批次')
            for inv in candidates:
                available = whole(inv.get('available'), '批次可用库存')
                take = min(available, qty)
                if take:
                    self.delta(c, actor, inv, -take, -take, 'outbound-orders', rid, row['order_sn'])
                    qty -= take
                if qty == 0:
                    break
            require(qty == 0, '实际可用库存不足')
        self.set_stock_state(c, 'outbound-orders', rid, 'posted')
        self.change(c, 'outbound-orders', rid, {'status_text': '已出库', 'actual_shipped_at': now()}, actor, internal=True)
        if row.get('to_warehouse_name'):
            matches = self.exact(c, 'warehouses', 'name', row['to_warehouse_name'])
            require(len(matches) == 1 and matches[0].get('status_text') != '停用', '调拨目的仓无效')
            c.execute(insert(self.db.tables['stock_transfers']).values(record_id=rid, destination_id=matches[0]['id'],
                destination_name=row['to_warehouse_name'], state='in_transit', created_at=now()))
        return {'id': rid, 'reused': False}

    def transfer_receive(self, c, actor, row):
        t = self.db.tables['stock_transfers']
        transfer = c.execute(select(t).where(t.c.record_id == row['id'])).mappings().first()
        require(transfer is not None, '没有已发出的调拨')
        if transfer['state'] == 'received':
            return {'id': row['id'], 'reused': True}
        inbound = self.create(c, 'inbound-orders', {'order_sn': 'TR-IN-'+row['order_sn'],
            'warehouse_name': transfer['destination_name'], 'type': 2, 'inbound_kind': '调拨入库', 'store_id': row.get('store_id'),
            'store_name': row.get('store_name'), 'quantity': sum(whole(i.get('quantity')) for i in row['item_list']),
            'item_list': [{**i, 'available_qty': whole(i['quantity']), 'defective_qty': 0} for i in row['item_list']]},
            actor, internal=True)
        self.inbound(c, actor, inbound)
        c.execute(update(t).where(t.c.record_id == row['id']).values(state='received', received_at=now()))
        return {'id': row['id'], 'inbound_id': inbound['id'], 'reused': False}

    def reverse(self, c, actor, resource, row, reason):
        require(reason and len(reason.strip()) >= 3, '必须填写冲销原因')
        state = self.stock_state(c, resource, row['id'])
        if state == 'reversed':
            return {'id': row['id'], 'reused': True}
        require(state == 'posted', '只有已过账单据可冲销')
        require(not row.get('sales_order_id') and not row.get('source_return_id'), '关联销售或退货单据须由原流程处理')
        t = self.db.tables['stock_ledger']
        ledgers = c.execute(select(t).where(t.c.resource == resource, t.c.record_id == row['id'],
            t.c.operation == 'post').order_by(t.c.id.desc())).mappings().all()
        for entry in ledgers:
            later = c.execute(select(t.c.id).where(t.c.inventory_id == entry['inventory_id'], t.c.id > entry['id'])).first()
            require(not later, '存在下游库存流水，须先逆序处理')
            inv = self.get(c, 'inventory', entry['inventory_id'])
            defective = None
            if resource == 'inbound-orders':
                defective = whole(inv.get('defective'), '原不良数量')-(entry['delta_quantity']-entry['delta_available'])
                require(defective >= 0, '次品库存冲销不一致')
            self.delta(c, actor, inv, -entry['delta_quantity'], -entry['delta_available'],
                resource, row['id'], row['order_sn'], 'reverse', defective)
        self.set_stock_state(c, resource, row['id'], 'reversed')
        self.change(c, resource, row['id'], {'status_text': '已冲销'}, actor, internal=True)
        return {'id': row['id'], 'reused': False}

    def batch_stock(self, c, actor, resource, action, body):
        ids = body.get('ids')
        require(isinstance(ids, list) and 1 <= len(ids) <= 100 and all(type(i) is int and i > 0 for i in ids), '需要1至100个有效单据ID')
        ok, fail = [], []
        for rid in dict.fromkeys(ids):
            try:
                with c.begin_nested():
                    row = self.get(c, resource, rid, actor)
                    if action == 'reverse':
                        result = self.reverse(c, actor, resource, row, body.get('reason'))
                    elif action == 'receive-transfer':
                        result = self.transfer_receive(c, actor, row)
                    else:
                        result = self.inbound(c, actor, row) if resource == 'inbound-orders' else self.outbound(c, actor, row)
                    self.event(c, actor, resource, rid, action, body)
                    ok.append(result)
            except ErpError as e:
                fail.append({'id': rid, 'code': e.code, 'message': e.message})
        return {'code': 0, 'message': 'success', 'data': {'success': len(ok), 'fail': len(fail),
            'successList': ok, 'failList': fail}}

    def approval(self, c, actor, resource, row):
        number_key = 'order_sn' if resource == 'purchase-orders' else 'plan_no'
        kind = '采购单' if resource == 'purchase-orders' else 'FBA发货计划'
        matches = [r for r in self.all(c, 'approvals') if r.get('business_no') == row[number_key]
                   and r.get('business_type') == kind and r.get('status_text') == '审批中']
        if matches:
            return matches[0]
        return self.create(c, 'approvals', {'request_no': 'AP-'+resource+'-'+str(row['id'])+'-'+str(row['_version']),
            'business_type': kind, 'business_no': row[number_key], 'status_text': '审批中',
            'applicant': actor['username'], 'submitted_at': now(), 'business_id': row['id'], 'resource': resource}, actor, internal=True)

    def workflow(self, c, actor, resource, rid, action, body):
        row = self.get(c, resource, rid, actor)
        changes = {}
        if resource == 'approvals':
            decision = body.get('decision')
            require(decision in {'approve', 'reject'}, 'decision必须为approve或reject')
            target = '已通过' if decision == 'approve' else '已驳回'
            if row.get('status_text') == target:
                return row
            require(row.get('status_text') == '审批中', '已决定审批不能反转')
            require(row.get('applicant') != actor['username'], '申请人不能审批自己的单据')
            res = row.get('resource') or ('purchase-orders' if row.get('business_type') == '采购单' else 'shipping-plans')
            records = self.exact(c, res, 'order_sn' if res == 'purchase-orders' else 'plan_no', row.get('business_no'))
            require(len(records) == 1, '审批关联单据不存在')
            self.get(c, res, records[0]['id'], actor)
            self.change(c, res, records[0]['id'], {'status_text': '待下单' if res == 'purchase-orders' and decision == 'approve' else
                '待生成发货单' if decision == 'approve' else '已驳回', **({'approval_status': target} if res == 'shipping-plans' else {})}, actor, internal=True)
            changes = {'status_text': target, 'approver': actor['username'], 'decided_at': now()}
        elif resource == 'purchase-orders':
            status = row.get('status_text')
            if action == 'submit':
                if status == '待审核':
                    return row
                require(status in {'待提交', '已驳回'}, '采购状态不能提交')
                require(row.get('item_list'), '采购明细不能为空')
                for key in ['supplier_name', 'warehouse_name', 'purchase_user', 'purchase_currency', 'planned_arrival', 'tax_rate', 'freight', 'other_fee']:
                    require(row.get(key) is not None and row[key] != '', key+'未知，请补齐后提交')
                require(len(self.exact(c, 'users', 'username', row['purchase_user'])) == 1, '采购员必须关联ERP人员')
                for item in row['item_list']:
                    whole(item.get('quantity'), '采购数量', True)
                    number(item.get('unit_price'), '采购单价')
                for key in ['tax_rate', 'freight', 'other_fee']:
                    number(row[key], key)
                require(row.get('amount') is not None, '采购总金额未知，请补齐')
                approval = self.approval(c, actor, resource, row)
                changes = {'status_text': '待审核', 'approval_no': approval['request_no']}
            elif action == 'place-order':
                if status == '待到货':
                    return row
                require(status == '待下单', '采购审批尚未通过')
                changes = {'status_text': '待到货', 'pending_qty': sum(whole(i['quantity']) for i in row['item_list']), 'received_qty': 0,
                    'item_list': [{**i, 'received_qty': 0, 'pending_qty': whole(i['quantity'])} for i in row['item_list']]}
            elif action == 'void':
                require(status in {'待提交', '已驳回', '已作废'}, '仅未执行采购可作废')
                changes = {'status_text': '已作废'}
            elif action in {'payment-history', 'record-payment'}:
                return self.payment(c, actor, row, body if action == 'record-payment' else None, purchase=True)
            elif action == 'finish-arrival':
                require(body.get('reason'), '结束到货必须填写原因')
                require(status in {'待到货', '部分入库'}, '采购状态不可结案')
                changes = {'status_text': '已完成', 'pending_qty': 0, 'arrival_closed_reason': body['reason']}
            else:
                raise ErpError('ACTION_NOT_SUPPORTED', '采购动作不存在', 404)
        elif resource == 'replenishment' and action == 'create-purchase':
            if row.get('purchase_order_id'):
                return self.get(c, 'purchase-orders', row['purchase_order_id'], actor)
            require(row.get('sku') and row.get('suggested_qty') is not None, '采购计划缺少SKU或数量')
            product = self.exact(c, 'products', 'sku', row['sku'])[0]
            po = self.create(c, 'purchase-orders', {'order_sn': 'PO-'+row['recommendation_no'],
                'supplier_name': body.get('supplier_name'), 'warehouse_name': body.get('warehouse_name'),
                'source_plan_no': row['recommendation_no'], 'item_list': [{'sku': row['sku'],
                    'quantity': whole(row['suggested_qty']), 'unit_price': product.get('cost')}]}, actor, internal=True)
            self.change(c, resource, rid, {'status_text': '已生成采购单', 'purchase_order_id': po['id']}, actor, internal=True)
            return po
        elif resource == 'supplier-deliveries':
            if action == 'inspect':
                items = body.get('item_list')
                require(items and row.get('item_list'), '需要逐SKU质检明细')
                expected = {i['sku']: i for i in row['item_list']}
                require(len(items) == len(expected) and {i.get('sku') for i in items} == set(expected), '质检SKU范围不一致或重复')
                for i in items:
                    good, bad = whole(i.get('available_qty'), '合格数量'), whole(i.get('defective_qty'), '不良数量')
                    qty = whole(expected[i['sku']].get('received_qty', expected[i['sku']].get('quantity')), '实收数量')
                    require(good+bad == qty, '质检数量须等于实际收货量')
                changes = {'item_list': [{**expected[i['sku']], **i} for i in items], 'qc_status': '已检'}
                for inbound in self.exact(c, 'inbound-orders', 'source_delivery_id', rid):
                    require(self.stock_state(c, 'inbound-orders', inbound['id']) is None, '已过账入库不能重做质检')
                    self.change(c, 'inbound-orders', inbound['id'], {'item_list': [{**i, 'quantity': whole(i.get('received_qty', i.get('quantity')))} for i in changes['item_list']], 'qc_status': '已检'}, actor, internal=True)
            elif action == 'receive':
                existing = self.exact(c, 'inbound-orders', 'source_delivery_id', rid)
                if existing:
                    return {'delivery': row, 'inbound': existing[0], 'inbound_id': existing[0]['id'], 'reused': True}
                po = self.exact(c, 'purchase-orders', 'order_sn', row.get('purchase_order_sn'))
                require(len(po) == 1 and po[0].get('status_text') in {'待到货', '部分入库'}, '采购单未下单或已结案')
                require(row.get('inspection_type') != '预检' or row.get('qc_status') == '已检', '预检完成前不能收货')
                items = row.get('item_list')
                require(items, '收货商品明细不能为空')
                if body.get('item_list'):
                    actuals = body['item_list']
                    require(len(actuals) == len(items) and {i.get('sku') for i in actuals} == {i['sku'] for i in items}, '实收SKU范围不一致或重复')
                    actual_by_sku = {i['sku']: whole(i.get('received_qty', i.get('quantity')), '人工实收数量') for i in actuals}
                    items = [{**i, 'received_qty': actual_by_sku[i['sku']]} for i in items]
                planned = {i['sku']: whole(i.get('quantity'), '采购数量') for i in po[0]['item_list']}
                received = {sku: 0 for sku in planned}
                for old in self.exact(c, 'inbound-orders', 'purchase_order_sn', po[0]['order_sn']):
                    for i in old.get('item_list') or []:
                        require(i.get('quantity') is not None, '已有入库明细数量未知')
                        received[i['sku']] = received.get(i['sku'], 0)+whole(i['quantity'])
                actual = []
                for item in items:
                    q = item.get('received_qty', row.get('received_qty') if len(items) == 1 else None)
                    qty = whole(q, '人工实收数量')
                    require(item['sku'] in planned and received[item['sku']]+qty <= planned[item['sku']], '实收超过采购剩余量')
                    received[item['sku']] += qty
                    actual.append({**item, 'quantity': qty})
                total = sum(i['quantity'] for i in actual)
                inbound = self.create(c, 'inbound-orders', {'order_sn': 'IN-'+row['delivery_no'],
                    'type': 1, 'warehouse_name': row['warehouse_name'], 'supplier_name': row.get('supplier_name'),
                    'purchase_order_sn': row['purchase_order_sn'], 'quantity': total, 'item_list': actual,
                    'store_id': row.get('store_id'), 'store_name': row.get('store_name'), 'source_delivery_id': rid}, actor, internal=True)
                self.change(c, resource, rid, {'status_text': '已收货', 'received_qty': total, 'item_list': items}, actor, internal=True)
                pending = sum(planned[k]-received[k] for k in planned)
                self.change(c, 'purchase-orders', po[0]['id'], {'received_qty': sum(received.values()),
                    'pending_qty': pending, 'status_text': '部分入库' if pending else '已完成',
                    'item_list': [{**i, 'received_qty': received[i['sku']], 'pending_qty': planned[i['sku']]-received[i['sku']]} for i in po[0]['item_list']]}, actor, internal=True)
                return {'delivery': self.get(c, resource, rid), 'inbound': inbound, 'inbound_id': inbound['id'], 'reused': False}
            else:
                raise ErpError('ACTION_NOT_SUPPORTED', '收货动作不存在', 404)
        elif resource == 'shipping-plans':
            if action == 'submit':
                require(row.get('approval_status') in {'未提交', '已驳回', '审批中'}, '计划状态不能提交')
                a = self.approval(c, actor, resource, row)
                changes = {'status_text': '待审核', 'approval_status': '审批中', 'approval_no': a['request_no']}
            elif action in {'lock', 'release'}:
                require(row.get('approval_status') == '已通过', '计划审批未通过')
                return self.reservation(c, actor, resource, row, action == 'lock')
            elif action == 'create-delivery':
                require(row.get('approval_status') == '已通过', '计划审批未通过')
                old = self.exact(c, 'fba-delivery-orders', 'plan_no', row['plan_no'])
                if old:
                    return old[0]
                require(row.get('item_list'), '发货计划需要逐SKU明细')
                delivery = self.create(c, 'fba-delivery-orders', {'delivery_order_no': 'FBA-'+row['plan_no'],
                    'plan_no': row['plan_no'], 'shipment_id': row.get('shipment_id'), 'store_name': row.get('store_name'),
                    'store_id': row.get('store_id'),
                    'warehouse_name': row.get('warehouse_name'), 'destination': row.get('destination'),
                    'item_list': row['item_list'], 'fba_workflow': {'managed': True, 'state': 'awaiting-allocation'}}, actor, internal=True)
                self.change(c, resource, rid, {'status_text': '已生成发货单'}, actor, internal=True)
                return delivery
            else:
                raise ErpError('ACTION_NOT_SUPPORTED', '发货计划动作不存在', 404)
        elif resource == 'fba-delivery-orders':
            if action in {'allocate', 'release'}:
                return self.reservation(c, actor, resource, row, action == 'allocate')
            if action == 'dispatch':
                if row.get('status_text') in {'运输中', '部分签收', '已签收'}:
                    require(body.get('carrier') == row.get('carrier') and body.get('tracking_no') == row.get('tracking_no'), '已发货凭证不一致')
                    return row
                require(row.get('allocation') and row.get('status_text') == '待发货', '须先分配库存')
                require(body.get('carrier') and body.get('tracking_no'), '实际承运商和物流单号必填')
                for allocated in row['allocation']:
                    inv = self.get(c, 'inventory', allocated['inventory_id'])
                    self.delta(c, actor, inv, -allocated['quantity'], 0, resource, rid, row['delivery_order_no'])
                changes = {'status_text': '运输中', 'shipped_qty': sum(i['quantity'] for i in row['allocation']),
                           'carrier': body['carrier'], 'tracking_no': body['tracking_no'], 'shipped_at': now(), 'received_qty': 0, 'receipts': [],
                           'item_list': [{**i, 'shipped_qty': whole(i['quantity']), 'received_qty': 0} for i in row['item_list']]}
            elif action == 'receive':
                require(row.get('status_text') in {'运输中', '部分签收'}, '只有在途货件可签收')
                qty = whole(body.get('quantity'), '实际签收量', True)
                received = whole(row.get('received_qty'), '既有签收量')
                shipped = whole(row.get('shipped_qty'), '实际发货量')
                require(received+qty <= shipped, '累计签收不能超过实发')
                if len(row.get('item_list') or []) > 1:
                    require(body.get('items'), '多SKU签收必须逐行填写')
                    quantities = {}
                    for i in body['items']:
                        quantities[i['sku']] = quantities.get(i['sku'], 0)+whole(i.get('quantity'), '逐行签收数量')
                    require(sum(quantities.values()) == qty, '逐行签收合计与总量不符')
                    shipped_by_sku = {}
                    for i in row.get('allocation') or []:
                        shipped_by_sku[i['sku']] = shipped_by_sku.get(i['sku'], 0)+i['quantity']
                    for receipt in row.get('receipts') or []:
                        for i in receipt.get('items') or []:
                            quantities[i['sku']] = quantities.get(i['sku'], 0)+i['quantity']
                    require(all(k in shipped_by_sku and v <= shipped_by_sku[k] for k, v in quantities.items()), 'SKU累计签收超过实发')
                receipt_items = body.get('items') or [{'sku': row['item_list'][0]['sku'], 'quantity': qty}]
                require(len({i['sku'] for i in receipt_items}) == len(receipt_items), '签收SKU重复')
                newly_received = {i['sku']: whole(i.get('quantity'), '本次签收量') for i in receipt_items}
                updated_items = []
                for i in row['item_list']:
                    actual = whole(i.get('received_qty'), '原签收量')+newly_received.get(i['sku'], 0)
                    require(actual <= whole(i.get('shipped_qty')), 'SKU签收超过实发')
                    updated_items.append({**i, 'received_qty': actual})
                require(set(newly_received) <= {i['sku'] for i in updated_items} and sum(newly_received.values()) == qty, '签收SKU或合计不匹配')
                changes = {'received_qty': received+qty, 'received_at': now(), 'item_list': updated_items,
                           'receipts': (row.get('receipts') or [])+[{**body, 'created_at': now()}],
                           'status_text': '已签收' if received+qty == shipped else '部分签收'}
            else:
                raise ErpError('ACTION_NOT_SUPPORTED', 'FBA动作不存在', 404)
        elif resource == 'shipments' and action == 'create-delivery':
            old = self.exact(c, 'fba-delivery-orders', 'shipment_id', row['shipment_id'])
            if old:
                return old[0]
            raise ErpError('SHIPPING_PLAN_REQUIRED', '请先创建关联发货计划并审批，不能从货件推测明细', 409)
        else:
            raise ErpError('ACTION_NOT_SUPPORTED', '工作流动作不存在', 404)
        result = self.change(c, resource, rid, changes, actor, internal=True)
        self.event(c, actor, resource, rid, action, body)
        return result

    def reservation(self, c, actor, resource, row, reserve):
        existing = row.get('allocation') or []
        if existing and reserve:
            return row
        if not reserve:
            require(row.get('status_text') not in {'运输中', '部分签收', '已签收'}, '已发货不能释放配货')
            for a in existing:
                inv = self.get(c, 'inventory', a['inventory_id'])
                self.delta(c, actor, inv, 0, a['quantity'], resource, row['id'], row.get('plan_no') or row.get('delivery_order_no'), 'release')
            return self.change(c, resource, row['id'], {'allocation': [], 'locked_quantity': 0,
                'fba_workflow': {'managed': True, 'allocation': {'state': 'released'}},
                **({'status_text': '待配货'} if resource == 'fba-delivery-orders' else {})}, actor, internal=True)
        if resource == 'fba-delivery-orders':
            plans = self.exact(c, 'shipping-plans', 'plan_no', row.get('plan_no'))
            if plans and plans[0].get('allocation'):
                existing = plans[0]['allocation']
                self.change(c, 'shipping-plans', plans[0]['id'], {'allocation': [], 'locked_quantity': 0,
                    'fba_workflow': {'managed': True, 'allocation': {'state': 'transferred'}}}, actor, internal=True)
        allocated = copy.deepcopy(existing)
        if not allocated:
            require(row.get('item_list'), '配货需要逐SKU明细')
            store_id = row.get('store_id')
            if store_id is None and row.get('store_name'):
                stores = self.exact(c, 'store-authorizations', 'store_name', row['store_name'])
                require(len(stores) == 1, '配货店铺归属未知，请人工补齐')
                store_id = stores[0]['id']
            for item in row['item_list']:
                remaining = whole(item.get('quantity'), '配货数量', True)
                for inv in self.all(c, 'inventory'):
                    if inv['sku'] != item['sku'] or inv['warehouse_name'] != row['warehouse_name'] or not self.visible(c, 'inventory', inv, actor):
                        continue
                    if store_id is not None and inv.get('store_id') not in {None, store_id}:
                        continue
                    take = min(remaining, whole(inv.get('available'), '可用库存'))
                    if take:
                        self.delta(c, actor, inv, 0, -take, resource, row['id'], row.get('plan_no') or row.get('delivery_order_no'), 'reserve')
                        allocated.append({'inventory_id': inv['id'], 'sku': item['sku'], 'quantity': take})
                        remaining -= take
                    if not remaining:
                        break
                require(remaining == 0, '库存不足，整笔配货回滚')
        return self.change(c, resource, row['id'], {'allocation': allocated, 'locked_quantity': sum(i['quantity'] for i in allocated),
            'fba_workflow': {'managed': True, 'allocation': {'state': 'allocated'}},
            **({'status_text': '待发货'} if resource == 'fba-delivery-orders' else {})}, actor, internal=True)

    def payment(self, c, actor, row, body, purchase=False):
        resource = 'purchase-orders' if purchase else 'sales-orders'
        table = self.db.tables['purchase_payments'] if purchase else None
        payments = row.get('payments') or []
        if body is None:
            return {'items': payments, 'total': len(payments), 'settlement': {'currency': row.get('purchase_currency'), 'payments': payments}}
        require(body.get('reference'), '付款凭证号必填')
        currency = row.get('purchase_currency' if purchase else 'currency')
        require(currency and body.get('currency') == currency, '付款币种必须等于原单币种')
        amount = number(body.get('amount'), '实际付款金额', True)
        total = number(row.get('amount'), '原单金额')
        old = [p for p in payments if p['reference'] == body['reference']]
        if old:
            require(old[0]['amount'] == str(amount), '同凭证付款金额不一致')
            return row
        paid = sum((Decimal(p['amount']) for p in payments if not p.get('reversed')), Decimal(0))
        require(paid+amount <= total, '累计付款不能超过原单金额')
        finance = self.create(c, 'finance', {'reference_no': body['reference'], 'type': '采购付款' if purchase else '销售收款',
            'currency': currency, 'amount': str(-amount if purchase else amount), 'occurred_at': body.get('paid_at', now()),
            'status_text': '已登记', 'source_resource': resource, 'source_id': row['id']}, actor, internal=True)
        payments.append({'reference': body['reference'], 'amount': str(amount), 'finance_id': finance['id'], 'currency': currency, 'paid_at': body.get('paid_at', now())})
        changes = {'payments': payments, 'payment_status': '已付款' if purchase and paid+amount == total else
                   '已支付' if paid+amount == total else '部分付款'}
        if not purchase and paid+amount == total:
            changes['status_text'] = '待发货'
            changes['workflow_state'] = 'paid'
        return self.change(c, resource, row['id'], changes, actor, internal=True)
