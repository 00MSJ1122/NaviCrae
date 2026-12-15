import copy
from decimal import Decimal
from sqlalchemy import insert, select, update
from .database import dumps, unpack
from .security import ErpError, now, require
from .service import whole, number
from .workflows import Workflows


class ExtendedWorkflows(Workflows):
    def count_create(self, c, actor, body):
        warehouse = self.get(c, 'warehouses', body['warehouse_id'], actor)
        require(body.get('count_no') and body.get('reason'), '盘点单号和原因必填')
        active = [r for r in self.all(c, 'stock-counts') if r['warehouse_id'] == warehouse['id']
                  and r['state'] in {'draft', 'submitted', 'approved', 'rejected'}]
        require(not active, '该仓库已有活动盘点')
        snapshot = [r for r in self.all(c, 'inventory') if r.get('wid') == warehouse['id']]
        require(snapshot, '仓库暂无库存，不能用空集合推定盘点完成')
        for r in snapshot:
            whole(r.get('quantity'), '原库存')
            whole(r.get('available'), '原可用库存')
            whole(r.get('defective'), '原不良库存')
            require(all(whole(r.get(k), k) == 0 for k in ['reserved', 'frozen', 'unavailable_other']), '预占、冻结或其他不可用量未知或非零，须核清后盘点')
        return self.create(c, 'stock-counts', {'count_no': body['count_no'], 'warehouse_id': warehouse['id'],
            'warehouse_name': warehouse['name'], 'reason': body['reason'], 'state': 'draft', 'revision': 1,
            'snapshot': {'warehouse_id': warehouse['id'], 'warehouse_name': warehouse['name'], 'rows': snapshot},
            'counts': [], 'created_by': actor['username'], 'approved_by': None,
            'posted_at': None, 'reversed_at': None}, actor, internal=True)

    def count_view(self, row):
        counts = {i['inventory_id']: i for i in row.get('counts') or []}
        lines = []
        for r in row.get('snapshot', {}).get('rows', []):
            actual = counts.get(r['id'], {})
            lines.append({'id': r['id'], 'inventory_id': r['id'], 'sku': r['sku'], 'batch_no': r.get('batch_no'),
                'expected_good': r.get('quantity')-r.get('defective'), 'expected_defective': r.get('defective'),
                'good': actual.get('good'), 'defective': actual.get('defective'),
                'quantity': r.get('quantity'), 'available': r.get('available'), 'unavailable_other': r.get('unavailable_other'),
                'delta_quantity': actual.get('good')+actual.get('defective')-r['quantity'] if actual else None,
                'delta': actual.get('good')+actual.get('defective')-r['quantity'] if actual else None})
        expected = sum(i['quantity'] for i in row.get('snapshot', {}).get('rows', []))
        counted = sum(i['good']+i['defective'] for i in counts.values()) if len(counts) == len(lines) else None
        return {**row, 'lines': lines, 'events': row.get('events') or [], 'totals': {
            'expected': expected, 'counted': counted, 'quantity': expected, 'counted_quantity': counted,
            'delta_quantity': counted-expected if counted is not None else None}}

    def count_update(self, c, actor, rid, body):
        row = self.get(c, 'stock-counts', rid, actor)
        require(body.get('revision') == row['revision'], '盘点版本已变更')
        require(row['state'] in {'draft', 'rejected'}, '盘点状态不可编辑')
        require(body.get('reason'), '盘点原因必填')
        counts = body.get('counts')
        require(isinstance(counts, list), '盘点明细必须为数组')
        expected = {r['id'] for r in row['snapshot']['rows']}
        require(len({i.get('inventory_id') for i in counts}) == len(counts), '盘点行重复')
        for i in counts:
            require(i.get('inventory_id') in expected, '盘点行不在快照范围')
            whole(i.get('good'), '实盘良品数')
            whole(i.get('defective'), '实盘次品数')
        row = self.change(c, 'stock-counts', rid, {'counts': counts, 'reason': body['reason'],
            'revision': row['revision']+1}, actor, internal=True)
        return self.count_view(row)

    def count_action(self, c, actor, rid, action, body):
        row = self.get(c, 'stock-counts', rid, actor)
        require(body.get('revision') == row['revision'], '盘点版本已变更')
        require(body.get('reason'), '盘点操作原因必填')
        transitions = {'submit': ({'draft', 'rejected'}, 'submitted'), 'approve': ({'submitted'}, 'approved'),
            'reject': ({'submitted'}, 'rejected'), 'post': ({'approved'}, 'posted'),
            'cancel': ({'draft', 'rejected', 'submitted', 'approved'}, 'cancelled'), 'reverse': ({'posted'}, 'reversed')}
        require(action in transitions and row['state'] in transitions[action][0], '盘点状态不允许该动作')
        changes = {'state': transitions[action][1], 'revision': row['revision']+1}
        if action in {'submit', 'post'}:
            require({i['inventory_id'] for i in row['counts']} == {i['id'] for i in row['snapshot']['rows']}, '必须逐行人工填写完整盘点结果')
        if action in {'approve', 'reject'}:
            require(row['created_by'] != actor['username'], '盘点创建人不能审批自己的盘点')
            changes['approved_by'] = actor['username'] if action == 'approve' else None
        if action == 'post':
            for before in row['snapshot']['rows']:
                current = self.get(c, 'inventory', before['id'])
                require(all(current.get(k) == before.get(k) for k in ['quantity', 'available', 'defective', '_version']), '库存快照已变化，请重新盘点')
            for item in row['counts']:
                inv = self.get(c, 'inventory', item['inventory_id'])
                dq = item['good']+item['defective']-inv['quantity']
                da = item['good']-inv['available']
                self.delta(c, actor, inv, dq, da, 'stock-counts', rid, row['count_no'], defective=item['defective'])
            changes['posted_at'] = now()
        if action == 'reverse':
            ledger = self.db.tables['stock_ledger']
            entries = c.execute(select(ledger).where(ledger.c.resource == 'stock-counts', ledger.c.record_id == rid)).mappings().all()
            for entry in entries:
                require(not c.execute(select(ledger.c.id).where(ledger.c.inventory_id == entry['inventory_id'], ledger.c.id > entry['id'])).first(), '有下游库存流水，不能冲销盘点')
                inv = self.get(c, 'inventory', entry['inventory_id'])
                original = next(i for i in row['snapshot']['rows'] if i['id'] == inv['id'])
                self.delta(c, actor, inv, -entry['delta_quantity'], -entry['delta_available'], 'stock-counts', rid,
                           row['count_no'], 'reverse', original.get('defective'))
            changes['reversed_at'] = now()
        events = row.get('events') or []
        changes['events'] = events+[{'action': action, 'actor': actor['username'], 'reason': body['reason'], 'created_at': now()}]
        self.event(c, actor, 'stock-counts', rid, action, body)
        return self.count_view(self.change(c, 'stock-counts', rid, changes, actor, internal=True))

    def sales(self, c, actor, rid, action=None, body=None):
        row = self.get(c, 'sales-orders', rid, actor)
        body = body or {}
        state = row.get('workflow_state', 'paid' if row.get('payments') and row.get('payment_status') == '已支付' else 'unpaid')
        if action is None:
            batches = [{**b, 'item_list': b.get('items', []), 'created_at': b.get('shipped_at')} for b in row.get('shipments') or []]
            shipped = {}
            for batch in batches:
                for item in batch['item_list']:
                    shipped[item['sku']] = shipped.get(item['sku'], 0)+item['quantity']
            returned = {}
            for ret in self.exact(c, 'sales-returns', 'order_id', rid):
                if ret['state'] in {'authorized', 'received', 'refunded'}:
                    for item in ret['item_list']:
                        returned[item['sku']] = returned.get(item['sku'], 0)+item['quantity']
            remaining = [{**i, 'ordered_qty': whole(i.get('quantity')), 'shipped_qty': shipped.get(i['sku'], 0),
                'returnable_qty': shipped.get(i['sku'], 0)-returned.get(i['sku'], 0),
                'quantity': whole(i.get('quantity'))-shipped.get(i['sku'], 0)} for i in row.get('item_list') or []]
            batches = [{**b, 'order_id': rid} for b in batches]
            return {'managed': True, 'local_only': True, 'order_id': rid, 'order': row, 'state': state, 'payments': row.get('payments') or [],
                'shipments': batches, 'remaining_items': remaining, 'outbound_id': row.get('outbound_id'),
                'return_ids': [r['id'] for r in self.exact(c, 'sales-returns', 'order_id', rid)]}
        changes = {}
        if action == 'record-payment':
            return self.payment(c, actor, row, body, False)
        if action == 'freeze':
            require(state in {'unpaid', 'paid', 'partially-shipped'}, '订单状态不能冻结')
            changes = {'workflow_state': 'frozen-'+state, 'previous_state': state, 'status_text': '已冻结'}
        elif action == 'unfreeze':
            require(state.startswith('frozen-'), '订单未冻结')
            restored = row.get('previous_state')
            changes = {'workflow_state': restored, 'status_text': '部分发货' if restored == 'partially-shipped' else '待发货' if restored == 'paid' else '待支付'}
        elif action == 'cancel':
            require(state in {'unpaid', 'paid', 'frozen-unpaid', 'frozen-paid'} and not row.get('shipments'), '已发货订单不能取消')
            changes = {'workflow_state': 'cancelled', 'status_text': '已取消'}
        elif action == 'ship':
            if 'item_list' in body and 'items' not in body:
                body = {**body, 'items': body['item_list']}
            require(state in {'paid', 'partially-shipped'} and row.get('payment_status') == '已支付', '只有实际已付款且未冻结订单可发货')
            require(body.get('carrier') and body.get('tracking_no'), '实际物流信息必填')
            reference = body.get('reference')
            batches = row.get('shipments') or []
            if reference:
                old = [b for b in batches if b['reference'] == reference]
                if old:
                    require(old[0]['carrier'] == body['carrier'] and old[0]['tracking_no'] == body['tracking_no']
                            and old[0]['items'] == body.get('items'), '相同发货凭证内容不同')
                    return self.sales(c, actor, rid)
            else:
                require(not batches, '分批发货需要明确reference和items')
                reference = 'FULL-'+row['order_sn']
            items = body.get('items')
            if not items:
                require(not batches, '不能推定剩余发货量')
                items = copy.deepcopy(row.get('item_list'))
            require(items, '需要实际逐SKU发货明细')
            totals = {i['sku']: whole(i.get('quantity'), '原单数量') for i in row.get('item_list') or []}
            shipped = {sku: 0 for sku in totals}
            for b in batches:
                for i in b['items']:
                    shipped[i['sku']] += whole(i['quantity'])
            for i in items:
                qty = whole(i.get('quantity'), '实际发货数量', True)
                require(i.get('sku') in totals and shipped[i['sku']]+qty <= totals[i['sku']], '发货超过原订单数量')
                shipped[i['sku']] += qty
            outbound = self.create(c, 'outbound-orders', {'order_sn': 'SO-OUT-'+reference,
                'warehouse_name': row.get('shipping_warehouse'), 'store_name': row.get('store_name'),
                'store_id': row.get('store_id'), 'quantity': sum(i['quantity'] for i in items), 'item_list': items,
                'sales_order_id': rid}, actor, internal=True)
            self.outbound(c, actor, outbound)
            batches.append({'reference': reference, 'carrier': body['carrier'], 'tracking_no': body['tracking_no'],
                'items': items, 'outbound_id': outbound['id'], 'shipped_at': now()})
            complete = shipped == totals
            changes = {'workflow_state': 'shipped' if complete else 'partially-shipped', 'shipments': batches,
                'item_list': [{**i, 'shipped_qty': shipped[i['sku']]} for i in row['item_list']],
                'outbound_id': outbound['id'], 'tracking_no': body['tracking_no'], 'carrier': body['carrier'],
                'fulfillment_status': '已发货' if complete else '部分发货', 'status_text': '已发货' if complete else '部分发货'}
        else:
            raise ErpError('ACTION_NOT_SUPPORTED', '销售动作不存在', 404)
        self.change(c, 'sales-orders', rid, changes, actor, internal=True)
        self.event(c, actor, 'sales-orders', rid, action, body)
        return self.sales(c, actor, rid)

    def return_create(self, c, actor, body):
        order = self.get(c, 'sales-orders', body['order_id'], actor)
        require(order.get('shipments') and order.get('payments'), '需要实际收款与发货凭证')
        existing = self.exact(c, 'sales-returns', 'return_no', body['return_no'])
        if existing:
            require(all(existing[0].get(k) == v for k, v in body.items()), '退货编号已存在且内容不同')
            return existing[0]
        require(body.get('currency') == order.get('currency'), '退货币种必须与原单一致')
        number(body.get('refund_amount'), '申请退款金额')
        require(body.get('item_list') and body.get('reason'), '退货明细和原因必填')
        return self.create(c, 'sales-returns', {**body, 'store_id': order.get('store_id'), 'store_name': order.get('store_name'), 'warehouse_name': order.get('shipping_warehouse'),
            'events': [], 'quality_list': None, 'local_only': True, 'authorized_at': None,
            'received_at': None, 'refunded_at': None, 'inbound_id': None, 'finance_id': None}, actor, internal=True)

    def returns(self, c, actor, rid, action, body):
        row = self.get(c, 'sales-returns', rid, actor)
        order = self.get(c, 'sales-orders', row['order_id'], actor)
        state = row['state']
        changes = {}
        if action == 'authorize':
            if state == 'authorized':
                return self.return_view(c, row)
            require(state == 'draft', '退货状态不能授权')
            shipped = {}
            for b in order.get('shipments') or []:
                for i in b['items']:
                    shipped[i['sku']] = shipped.get(i['sku'], 0)+whole(i['quantity'])
            prior = [r for r in self.exact(c, 'sales-returns', 'order_id', row['order_id'])
                     if r['id'] != rid and r['state'] in {'authorized', 'received', 'refunded'}]
            for r in prior:
                for i in r['item_list']:
                    shipped[i['sku']] -= whole(i['quantity'])
            for i in row['item_list']:
                require(i['sku'] in shipped and 0 < whole(i['quantity']) <= shipped[i['sku']], '退货数量超过已发货可退量')
                shipped[i['sku']] -= whole(i['quantity'])
            paid = sum(Decimal(p['amount']) for p in order.get('payments') or [])
            claimed = sum((Decimal(str(r['refund_amount'])) for r in prior), Decimal(0))
            require(claimed+Decimal(str(row['refund_amount'])) <= paid, '退款申请超过实收可退额')
            changes = {'state': 'authorized', 'authorized_at': now()}
        elif action == 'cancel':
            require(state in {'draft', 'authorized'} and body.get('reason'), '只可取消未收货退货，并填写原因')
            changes = {'state': 'cancelled', 'cancel_reason': body['reason']}
        elif action == 'receive':
            if state in {'received', 'refunded'}:
                return self.return_view(c, row)
            require(state == 'authorized', '退货尚未授权')
            quality = body.get('quality_list')
            expected = {i['sku']: whole(i['quantity']) for i in row['item_list']}
            require(quality and {i.get('sku') for i in quality} == set(expected), '退货质检需要完整逐SKU明细')
            actual = []
            for i in quality:
                good, bad = whole(i.get('good', i.get('good_qty', i.get('available_qty'))), '实际合格量'), whole(i.get('defective', i.get('bad_qty', i.get('defective_qty'))), '实际不良量')
                require(good+bad == expected[i['sku']], '质检量与退货量不符')
                actual.append({'sku': i['sku'], 'quantity': good+bad, 'available_qty': good, 'defective_qty': bad})
            inbound = self.create(c, 'inbound-orders', {'order_sn': 'RET-IN-'+row['return_no'], 'type': 2, 'inbound_kind': '退货入库',
                'warehouse_name': row['warehouse_name'], 'store_name': order.get('store_name'), 'store_id': order.get('store_id'),
                'item_list': actual, 'quantity': sum(i['quantity'] for i in actual), 'source_return_id': rid}, actor, internal=True)
            self.inbound(c, actor, inbound)
            changes = {'state': 'received', 'received_at': now(), 'quality_list': [{**i, 'good_qty': a['available_qty'], 'bad_qty': a['defective_qty']} for i, a in zip(quality, actual)], 'inbound_id': inbound['id']}
        elif action == 'refund':
            require(state in {'received', 'refunded'}, '实际退货收货后才可登记退款')
            require(body.get('reference') and body.get('currency') == row['currency'], '实际退款凭证号及原币种必填')
            amount = number(body.get('amount'), '实际退款金额')
            require(amount == number(row['refund_amount']), '实际退款金额须与已批准金额一致')
            if state == 'refunded':
                require(body['reference'] == row['refund_reference'], '实际退款已登记，凭证不一致')
                return self.return_view(c, row)
            finance = self.create(c, 'finance', {'reference_no': body['reference'], 'type': '销售退款',
                'currency': row['currency'], 'amount': str(-amount), 'occurred_at': now(), 'status_text': '已登记',
                'source_resource': 'sales-returns', 'source_id': rid}, actor, internal=True)
            changes = {'state': 'refunded', 'finance_id': finance['id'], 'refund_reference': body['reference'], 'refunded_at': now()}
            self.change(c, 'sales-orders', order['id'], {'refund_status': '已退款'}, actor, internal=True)
        else:
            raise ErpError('ACTION_NOT_SUPPORTED', '退货动作不存在', 404)
        changes['events'] = (row.get('events') or [])+[{'action': action, 'actor': actor['username'], 'created_at': now()}]
        self.event(c, actor, 'sales-returns', rid, action, body)
        return self.return_view(c, self.change(c, 'sales-returns', rid, changes, actor, internal=True))

    def return_view(self, c, row):
        actual = None
        if row.get('finance_id'):
            f = self.get(c, 'finance', row['finance_id'])
            actual = {'amount': abs(f['amount']), 'currency': f['currency'], 'finance_id': f['id'],
                'reference': f['reference_no'], 'matched': True, 'occurred_at': f.get('occurred_at')}
        requested = {'amount': row.get('refund_amount'), 'currency': row.get('currency')}
        order = self.get(c, 'sales-orders', row['order_id'])
        return {**row, 'quality_list': row.get('quality_list') or [], 'refund_view': {'actual': actual, 'requested': requested,
                'order_sn': order['order_sn'], 'store_name': order.get('store_name'),
                'authorized': requested if row['state'] in {'authorized', 'received', 'refunded'} else None,
                'evidence_status': 'matched' if actual else 'unverified', 'status': 'matched' if actual else 'unverified'}, 'local_only': True}

    def amendment(self, c, actor, rid, action, body):
        row = self.get(c, 'purchase-amendments', rid, actor)
        po = self.get(c, 'purchase-orders', row['purchase_id'], actor)
        changes = {}
        if action == 'submit':
            require(row['state'] in {'draft', 'rejected'}, '变更状态不能提交')
            changes = {'state': 'submitted', 'submitted_by': actor['username']}
        elif action in {'approve', 'reject'}:
            require(row['state'] == 'submitted' and body.get('note'), '待审批变更需填写审批意见')
            require(row.get('submitted_by') != actor['username'], '提交人与审批人必须不同')
            changes = {'state': 'approved' if action == 'approve' else 'rejected', 'review_note': body['note']}
        elif action == 'apply':
            require(row['state'] == 'approved', '变更审批未通过')
            require(all(po.get(k) == v for k, v in row['original'].items()), '原采购单发生变化')
            require(not po.get('received_qty'), '已有收货的采购变更须人工核对')
            self.references(c, 'purchase-orders', row['proposed'])
            self.change(c, 'purchase-orders', po['id'], row['proposed'], actor, internal=True)
            changes = {'state': 'applied'}
        elif action == 'reverse-payment':
            require(body.get('reference') and body.get('reason'), '付款冲销须填写原付款凭证和原因')
            matches = [p for p in po.get('payments') or [] if p['reference'] == body['reference']]
            require(len(matches) == 1, '原付款凭证不存在')
            p = matches[0]
            require(not p.get('reversed'), '该付款已冲销')
            p['reversed'] = True
            p['reversal_reason'] = body['reason']
            self.create(c, 'finance', {'reference_no': 'REV-'+p['reference'], 'type': '采购付款冲销',
                'currency': p['currency'], 'amount': p['amount'], 'occurred_at': now(), 'status_text': '已登记'}, actor, internal=True)
            self.change(c, 'purchase-orders', po['id'], {'payments': po['payments'], 'payment_status': '待核对'}, actor, internal=True)
            return self.get(c, 'purchase-amendments', rid)
        else:
            raise ErpError('ACTION_NOT_SUPPORTED', '变更动作不存在', 404)
        self.event(c, actor, 'purchase-amendments', rid, action, body)
        return self.change(c, 'purchase-amendments', rid, changes, actor, internal=True)
