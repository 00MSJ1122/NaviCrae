"""Incrementally complete the user's apparel demo; default rolls back, --apply commits once."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
import json
from pathlib import Path
import sys
from sqlalchemy import insert, select
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from erp.database import Database, dumps, unpack
from erp.queries import Queries

BATCH = 'workspace-fields-20261117-v1'
OUT = ROOT/'var/apparel/apparel-20261116-v1/revisions'/BATCH
STAMP = datetime.now(timezone.utc).isoformat()


def dt(value):
    text = str(value)
    if len(text) == 10:
        text += 'T00:00:00+08:00'
    result = datetime.fromisoformat(text.replace('Z', '+00:00'))
    return result if result.tzinfo else result.replace(tzinfo=timezone(timedelta(hours=8)))


def complete(db, conn):
    s = Queries(db)
    actor = {'id': 1, 'username': 'workspace-data-maintenance', 'tenant_id': 1, 'scope': None}
    products, orders = s.all(conn, 'products'), s.all(conn, 'sales-orders')
    assert len(products) == 240 and len(orders) == 1000, 'USER_APPAREL_DATASET_REQUIRED'
    stores, warehouses = s.all(conn, 'store-authorizations'), s.all(conn, 'warehouses')
    wh = {r['name']: r['id'] for r in warehouses}
    inventory = s.all(conn, 'inventory')
    facts = s.all(conn, 'agent-facts')
    sales = [r for r in facts if r['kind'] == 'sales']
    periods = sorted({(r['period_start'], r['period_end']) for r in sales})
    keys = {(r['store_id'], r['warehouse_id'], r['sku'], r['period_start'], r['period_end']) for r in sales}
    by_sku = {r['sku']: r for r in products}
    changes = Counter()
    samples = []

    def patch(resource, row, data):
        delta = {k: v for k, v in data.items() if row.get(k) is None}
        if delta:
            s.change(conn, resource, row['id'], delta, actor, internal=True)
            changes[resource+'Fields'] += len(delta)

    for sku, key in [('SH2602-BK-XL', 'default_carton_qty'), ('SH2602-CA-XS', 'cost'), ('SH2602-CA-S', 'procurement_lead_days')]:
        row = by_sku[sku]
        peers = [p[key] for p in products if p['sku'].split('-')[0] == sku.split('-')[0] and p.get(key) is not None]
        assert peers, 'SAME_STYLE_PARAMETER_REQUIRED'
        value = Counter(peers).most_common(1)[0][0]
        patch('products', row, {key: value})
        samples.append({'sku': sku, 'field': key, 'value': value, 'basis': '用户授权补齐，参照同款商品参数'})

    scopes = sorted({(r['store_id'], r['wid'], r['sku']) for r in inventory})
    for sid, wid, sku in scopes:
        if not sku.startswith('PT2604-') or sku.split('-')[1] not in {'BK', 'WR'}:
            continue
        size = sku.split('-')[-1]
        size_rate = {'XS': Decimal('.4'), 'S': Decimal('.8'), 'M': Decimal('1.2'), 'L': Decimal('1'), 'XL': Decimal('.6')}[size]
        rate = size_rate * (Decimal('1.25') if sid == stores[0]['id'] else Decimal('1')) * (Decimal('1') + Decimal(sorted(wh.values()).index(wid))/Decimal(5))
        for start, end in periods:
            key = (sid, wid, sku, start, end)
            if key in keys:
                continue
            days = (date.fromisoformat(end)-date.fromisoformat(start)).days+1
            sold = int((rate*days).to_integral_value(rounding=ROUND_CEILING))
            s.create(conn, 'agent-facts', {'kind': 'sales', 'store_id': sid, 'warehouse_id': wid, 'sku': sku,
                'period_start': start, 'period_end': end, 'sold_qty': sold, 'open_demand_qty': 0, 'unit': '件',
                'proof': '用户授权模拟销量补齐；用于工作空间演示，非实际销售凭证；批次 '+BATCH}, actor, internal=True)
            keys.add(key)
            changes['sampleSalesFacts'] += 1
            if (start, end) == ('2026-11-01', '2026-11-15'):
                samples.append({'sku': sku, 'store_id': sid, 'warehouse_id': wid, 'sold_qty': sold, 'daily_sales': str(Decimal(sold)/days)})

    print(dumps({'phase': 'sales-completed', 'counts': dict(changes)}), flush=True)
    outbounds = {r['id']: r for r in s.all(conn, 'outbound-orders')}
    stockdocs = {(r['resource'], r['record_id']): dict(r) for r in conn.execute(select(db.tables['stock_documents'])).mappings()}
    for resource, rows, field in [('inbound-orders', s.all(conn, 'inbound-orders'), 'actual_received_at'), ('outbound-orders', list(outbounds.values()), 'actual_shipped_at')]:
        for row in rows:
            posted = stockdocs.get((resource, row['id']))
            if posted and posted.get('state') == 'posted' and posted.get('posted_at'):
                patch(resource, row, {field: str(posted['posted_at'])})

    for position, order in enumerate(orders, 1):
        if position % 200 == 0: print(dumps({'phase': 'order-fields', 'completed': position}), flush=True)
        start = dt(order['order_time'])
        shipped = {i['sku']: 0 for i in order['item_list']}
        for batch in order.get('shipments') or []:
            for line in batch.get('items') or []:
                shipped[line['sku']] += int(line['quantity'])
        lines = [{**i, 'allocated_qty': i.get('allocated_qty', shipped[i['sku']])} for i in order['item_list']]
        patch('sales-orders', order, {'promised_ship_at': (start+timedelta(days=2)).isoformat(),
            'promised_delivery_at': (start+timedelta(days=7)).isoformat(),
            'allocated_qty': sum(i['allocated_qty'] for i in lines),
            'field_proof': '用户授权示例承诺时效：下单后2天发货、7天送达；配货数量关联已有出库明细；'+BATCH})
        s.change(conn, 'sales-orders', order['id'], {'item_list': lines}, actor, internal=True)
        for line in lines:
            s.create(conn, 'order-allocations', {'store_id': order['store_id'], 'warehouse_id': wh[order['shipping_warehouse']],
                'order_id': order['id'], 'sku': line['sku'], 'quantity': line['allocated_qty'],
                'status': 'CONSUMED' if shipped[line['sku']] else 'UNALLOCATED',
                'allocated_at': (order.get('shipments') or [{}])[0].get('shipped_at'),
                'proof': '已出库数量关联原发货记录；未配货明确为0，不新增库存预占；'+BATCH}, actor, internal=True)
            changes['allocationRows'] += 1
        for batch in order.get('shipments') or []:
            outbound = outbounds[batch['outbound_id']]
            for line in batch['items']:
                events = order.get('tracking_events') or [{'status': 'SHIPPED', 'occurred_at': batch['shipped_at']}]
                for event in events:
                    if dt(event['occurred_at']) < dt(batch['shipped_at']):
                        continue
                    s.create(conn, 'delivery-events', {'store_id': order['store_id'], 'order_id': order['id'],
                        'outbound_id': outbound['id'], 'sku': line['sku'], 'quantity': line['quantity'],
                        'status': event['status'], 'occurred_at': dt(event['occurred_at']).isoformat(),
                        'tracking_no': batch['tracking_no'], 'reference': batch['reference'],
                        'proof': '关联现有销售订单客户物流记录及发货凭证；'+BATCH}, actor, internal=True)
                    changes['deliveryEvents'] += 1

    print(dumps({'phase': 'fulfillment-completed', 'counts': dict(changes)}), flush=True)
    for ret in s.all(conn, 'sales-returns'):
        order = next(r for r in orders if r['id'] == ret['order_id'])
        patch('sales-returns', ret, {'store_id': order['store_id'], 'store_name': order['store_name']})

    for po in s.all(conn, 'purchase-orders'):
        if not po.get('planned_arrival'):
            continue
        eta = dt(po['planned_arrival']).isoformat()
        patch('purchase-orders', po, {'previous_eta': eta, 'required_documents': ['COMMERCIAL_INVOICE']})
        if not po.get('store_id'):
            continue
        for line in po['item_list']:
            # This is a plan-confirmation node; it does not assert physical dispatch or receipt.
            s.create(conn, 'transport-events', {'store_id': po['store_id'], 'warehouse_id': wh[po['warehouse_name']],
                'purchase_id': po['id'], 'sku': line['sku'], 'node': 'PLAN_CONFIRMED',
                'occurred_at': dt(po.get('created_at')).isoformat(), 'eta': eta,
                'proof': '采购原单预计到货计划登记，不代表实际发运；'+BATCH}, actor, internal=True)
            changes['transportEvents'] += 1

    # Cohort denominator counts exact delivered orders; numerator counts linked quality returns.
    quality_orders = {r['order_id'] for r in s.all(conn, 'sales-returns') if '质量' in r.get('reason', '') or '破损' in r.get('reason', '')}
    cohort_groups = defaultdict(set)
    for order in orders:
        deliveries = [dt(e['occurred_at']) for e in order.get('tracking_events') or [] if e.get('status') == 'DELIVERED']
        if not deliveries:
            continue
        delivered = max(deliveries)
        bucket = 0 if datetime(2026, 10, 1, tzinfo=timezone.utc) <= delivered < datetime(2026, 10, 16, tzinfo=timezone.utc) else 1 if datetime(2026, 10, 16, tzinfo=timezone.utc) <= delivered < datetime(2026, 10, 31, tzinfo=timezone.utc) else None
        if bucket is not None:
            for line in order['item_list']:
                cohort_groups[(order['store_id'], line['sku'], bucket)].add(order['id'])
    for (sid, sku, bucket), ids in cohort_groups.items():
        start = datetime(2026, 10, 1 if bucket == 0 else 16, tzinfo=timezone.utc)
        end = start+timedelta(days=15)
        s.create(conn, 'quality-cohorts', {'store_id': sid, 'sku': sku, 'period_from': start.isoformat(),
            'period_to': end.isoformat(), 'mature_at': (end+timedelta(days=14)).isoformat(),
            'definition_id': 'delivered-order-14d-quality-v1', 'matured_orders': len(ids),
            'quality_complaints': len(ids & quality_orders),
            'proof': '按现有客户签收订单去重计分母，关联质量退货计分子；签收后14天成熟；'+BATCH}, actor, internal=True)
        changes['qualityCohorts'] += 1
    s.audit(conn, actor, 'POST', '/api/local/workspace-data-completion', {'batch': BATCH, 'counts': dict(changes), 'userAuthorizedSampleSales': True})
    return {'batch': BATCH, 'counts': dict(changes), 'samples': samples,
            'notes': ['销量与承诺时效为用户授权示例。', '客户签收、出入库时间关联原记录；未完结业务没有伪造完成值。', '现有审批、采购执行和库存数量均未改变。']}


def main():
    p=argparse.ArgumentParser();p.add_argument('--apply', action='store_true');args=p.parse_args()
    db=Database();assert db.engine.url.port == 13310 and db.engine.url.database == 'agent_erp'
    OUT.mkdir(parents=True, exist_ok=True)
    with db.transaction() as conn:
        db.lock(conn)
        prior=conn.execute(select(db.exports).where(db.exports.c.id == BATCH)).first()
        if prior:
            print(dumps({'alreadyApplied': True, 'batch': BATCH}));return
        if args.apply:
            resources=['products','agent-facts','sales-orders','sales-returns','inbound-orders','outbound-orders','purchase-orders']
            snapshot={r: Queries(db).all(conn,r) for r in resources}
            snapshot['coverage']=[dict(r) for r in conn.execute(select(db.coverage)).mappings()]
            (OUT/'before.json').write_text(dumps(snapshot),encoding='utf8')
        nested=conn.begin_nested()
        report=complete(db,conn)
        report['applied']=args.apply
        if args.apply:
            conn.execute(insert(db.exports).values(id=BATCH,data=dumps(report),created_at=STAMP));nested.commit()
        else:
            nested.rollback()
    (OUT/('applied.json' if args.apply else 'dry-run.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf8')
    print(dumps({'applied':args.apply,'counts':report['counts'],'report':str(OUT)}),flush=True)
    db.engine.dispose()


if __name__ == '__main__':main()
