"""Reduce the existing owner's apparel batch without rebuilding unrelated records."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import sys

from sqlalchemy import delete, insert, select, update

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'scripts')]
from erp.catalog import RESOURCES
from erp.database import Database, dumps, unpack
from erp.queries import Queries
from erp.security import Security, now
from populate_apparel import ASOF, BATCH, ApparelBatch, at, counts

ACTION = 'apparel-20261116-resize-1000-60'
OUTPUT = ROOT/'var/apparel'/BATCH
TARGET_ORDERS = 1000
TARGET_TICKETS = 60


class PreviewRollback(Exception):
    pass


def choose_evenly(rows, count):
    assert 0 <= count <= len(rows)
    if not count:
        return []
    return [rows[min(len(rows)-1, (2*i+1)*len(rows)//(2*count))] for i in range(count)]


def plan(s, c):
    orders = sorted(s.all(c, 'sales-orders'), key=lambda r: (r['order_time'], r['id']))
    tickets = sorted(s.all(c, 'customer-tickets'), key=lambda r: r['ticket_no'])
    assert len(orders) == 3000 and len(tickets) == 120, 'UNEXPECTED_SOURCE_COUNTS'
    by_number = {r['order_sn']: r for r in orders}
    by_id = {r['id']: r for r in orders}
    retained_tickets = tickets[-TARGET_TICKETS:]
    required = {r['order_id'] for r in s.all(c, 'sales-returns')}
    required.update(r['order_id'] for r in s.all(c, 'seller-feedback') if r.get('order_id'))
    required.update(by_number[r['order_sn']]['id'] for r in retained_tickets)
    for review in s.all(c, 'product-reviews'):
        key = review.get('source_record_key', '')
        assert key.startswith('RV-') and key[3:] in by_number
        required.add(by_number[key[3:]]['id'])
    batch = json.loads(c.execute(select(s.db.exports.c.data).where(s.db.exports.c.id == BATCH)).scalar_one())
    required.update(r['id'] for r in batch['cases'] if r['resource'] == 'sales-orders')
    # Retain every recent order, so urgent demand and pending service cases remain represented.
    recent_from = str(ASOF.fromordinal(ASOF.toordinal()-30))
    required.update(r['id'] for r in orders if r['order_time'][:10] >= recent_from)
    keep = set(required)
    stores = sorted({r['store_id'] for r in orders})
    assert len(stores) == 2
    for sid in stores:
        store_orders = [r for r in orders if r['store_id'] == sid]
        keep.add(store_orders[0]['id'])
        remainder = TARGET_ORDERS//2-sum(r['id'] in keep for r in store_orders)
        keep.update(r['id'] for r in choose_evenly([r for r in store_orders if r['id'] not in keep], remainder))
    assert len(keep) == TARGET_ORDERS and required <= keep
    removed_orders = [r for r in orders if r['id'] not in keep]
    removed_tickets = [r for r in tickets if r not in retained_tickets]
    outbounds = [r for r in s.all(c, 'outbound-orders') if r.get('sales_order_id') in {o['id'] for o in removed_orders}]
    removed_ids = {r['id'] for r in removed_orders}
    assert all(r.get('workflow_state') == 'shipped' and r.get('payments') and r.get('shipments') for r in removed_orders)
    assert all(r['id'] in by_id for r in orders)
    removed_finance = [r for r in s.all(c, 'finance') if r.get('source_resource') == 'sales-orders' and r.get('source_id') in removed_ids]
    assert len(outbounds) == len(removed_orders) == len(removed_finance) == 2000
    return {'orders': orders, 'keepIds': keep, 'removedOrders': removed_orders, 'removedTickets': removed_tickets,
            'removedOutbounds': outbounds, 'removedFinance': removed_finance, 'batch': batch}


def remove_rows(db, c, resource, ids):
    ids = list(ids)
    if not ids:
        return
    table = db.tables[RESOURCES[resource]]
    c.execute(delete(table).where(table.c.id.in_(ids)))
    c.execute(delete(db.records).where(db.records.c.resource == resource, db.records.c.record_key.in_([str(x) for x in ids])))


def recompute_facts(s, c, kept_orders, inv, ledger):
    warehouse_names = {r['id']: r['name'] for r in s.all(c, 'warehouses')}
    grouped_orders, grouped_ledger = defaultdict(list), defaultdict(list)
    quality_totals = defaultdict(Counter)
    for inbound in s.all(c, 'inbound-orders'):
        if inbound.get('status_text') == '已入库':
            for item in inbound.get('item_list') or []:
                total = quality_totals[(inbound.get('store_id'), inbound['warehouse_name'], item['sku'])]
                total['inspected_qty'] += item['quantity']
                total['defective_qty'] += item.get('defective_qty', 0)
    for order in kept_orders:
        for item in order['item_list']:
            grouped_orders[(order['store_id'], order['shipping_warehouse'], item['sku'])].append((order, item))
    for entry in ledger:
        stock = inv[entry['inventory_id']]
        grouped_ledger[(stock['store_id'], stock['wid'], stock['sku'])].append(entry)
    changed = Counter()
    for fact in s.all(c, 'agent-facts'):
        key = (fact['store_id'], fact['warehouse_id'], fact['sku'])
        changes = {}
        if fact['kind'] == 'sales':
            sold, demand = 0, 0
            for order, item in grouped_orders[(key[0], warehouse_names[key[1]], key[2])]:
                if fact['period_start'] <= order['order_time'][:10] <= fact['period_end'] and order.get('workflow_state') != 'cancelled':
                    shipped = item.get('shipped_qty', 0)
                    sold += shipped
                    demand += item['quantity']-shipped
            changes = {'sold_qty': sold, 'open_demand_qty': demand}
        elif fact['kind'] == 'history':
            assert len(fact['as_of']) == 10
            if fact['as_of'] in {str(ASOF), str(ASOF.fromordinal(ASOF.toordinal()-1))}:
                source = grouped_ledger[key]
            else:
                cutoff = at(ASOF.fromisoformat(fact['as_of']), 0)
                source = [r for r in grouped_ledger[key] if r['created_at'] < cutoff or r['order_sn'].startswith('IB')]
            changes = {'stock': sum(r['delta_quantity'] for r in source), 'available': sum(r['delta_available'] for r in source)}
        elif fact['kind'] == 'quality':
            totals = quality_totals[(key[0], warehouse_names[key[1]], key[2])]
            changes = {k: totals[k] for k in ('inspected_qty', 'defective_qty')}
        changes = {k:v for k,v in changes.items() if fact.get(k) != v}
        if changes:
            s.change(c, 'agent-facts', fact['id'], changes, s.resize_actor, internal=True)
            changed[fact['kind']] += 1
    for row in s.all(c, 'replenishment'):
        product_index = s.resize_product_indexes[row['sku']]
        recent = [r for r in kept_orders if r['store_id'] == row['store_id'] and r['order_time'][:10] >= str(ASOF.fromordinal(ASOF.toordinal()-30))]
        sold = sum(i.get('shipped_qty', 0) for r in recent for i in r['item_list'] if i['sku'] == row['sku'])
        daily = round(sold/30, 4) if product_index < 230 else None
        if row['daily_sales'] != daily:
            s.change(c, 'replenishment', row['id'], {'daily_sales': daily}, s.resize_actor, internal=True)
            changed['replenishment'] += 1
    return dict(changed)


def validate_references(s, c, baseline_inventory):
    orders = s.all(c, 'sales-orders')
    ids, numbers = {r['id'] for r in orders}, {r['order_sn'] for r in orders}
    assert len(orders) == TARGET_ORDERS
    tickets = s.all(c, 'customer-tickets')
    assert len(tickets) == TARGET_TICKETS and all(r['order_sn'] in numbers for r in tickets)
    assert sorted(Counter(r['store_id'] for r in orders).values()) == [500, 500]
    assert sorted(Counter(r['store_id'] for r in tickets).values()) == [30, 30]
    assert all(r['order_id'] in ids for r in s.all(c, 'sales-returns'))
    assert all(r['order_id'] in ids for r in s.all(c, 'seller-feedback'))
    assert all(r['source_record_key'][3:] in numbers for r in s.all(c, 'product-reviews'))
    outbounds = {r['id']: r for r in s.all(c, 'outbound-orders')}
    assert all(not r.get('sales_order_id') or r['sales_order_id'] in ids for r in outbounds.values())
    assert all(r['source_id'] in ids for r in s.all(c, 'finance') if r.get('source_resource') == 'sales-orders')
    for resource, field in [('sales_shipments', 'order_id'), ('sales_workflow', 'order_id')]:
        assert all(r[field] in ids for r in c.execute(select(s.db.tables[resource])).mappings())
    initial = {r['id']:r for r in s.all(c, 'inbound-orders') if r['order_sn'].startswith('IB')}
    ledger = s.db.tables['stock_ledger']
    for entry in c.execute(select(ledger)).mappings():
        if entry['resource'] == 'outbound-orders':
            assert entry['record_id'] in outbounds
        if entry['resource'] == 'inbound-orders' and entry['record_id'] in initial:
            row = initial[entry['record_id']]
            line = next(i for i in row['item_list'] if i['sku'] == entry['sku'])
            assert entry['delta_quantity'] == line['quantity'] == line['available_qty']
    fields = ['quantity', 'available', 'reserved', 'frozen', 'defective', 'unavailable_other']
    for row in s.all(c, 'inventory'):
        assert all(row[k] == baseline_inventory[row['id']][k] for k in fields)
    return {'salesOrders': 1000, 'customerTickets': 60, 'ordersPerStore': [500, 500], 'ticketsPerStore': [30, 30],
            'referencesIntact': True, 'currentStockPreserved': True, 'recentDemandPreserved': True}


def resize(db, c, apply):
    s = Queries(db)
    s.resize_actor = Security(db).account(c, 1)
    p = plan(s, c)
    before = counts(db, c)
    removed_ids = {r['id'] for r in p['removedOrders']}
    outbound_ids = {r['id'] for r in p['removedOutbounds']}
    ledger_table = db.tables['stock_ledger']
    ledger_before = [unpack(r) for r in c.execute(select(ledger_table).order_by(ledger_table.c.id)).mappings()]
    inventory = {r['id']:r for r in s.all(c, 'inventory')}
    removed_entries = [r for r in ledger_before if r['resource'] == 'outbound-orders' and r['record_id'] in outbound_ids]
    removed_per_inventory = Counter()
    for entry in removed_entries:
        assert entry['delta_quantity'] == entry['delta_available'] < 0
        assert inventory[entry['inventory_id']]['order_sn'].startswith('IB'), 'NON_OPENING_STOCK_DEPENDENCY'
        removed_per_inventory[entry['inventory_id']] -= entry['delta_quantity']
    # Back up all affected native rows and extension metadata before committing anything.
    backup = {'action': ACTION, 'beforeCounts': before, 'tables': {}}
    table_names = ['sales_orders', 'customer_tickets', 'outbound_orders', 'finance', 'stock_documents',
                   'stock_ledger', 'inbound_orders', 'local_agent_facts', 'replenishment', 'sales_shipments', 'sales_workflow']
    for name in table_names:
        backup['tables'][name] = [dict(r) for r in c.execute(select(db.tables[name])).mappings()]
    metadata_resources = ['sales-orders', 'customer-tickets', 'outbound-orders', 'finance', 'inbound-orders', 'agent-facts', 'replenishment']
    backup['localRecordMeta'] = [dict(r) for r in c.execute(select(db.records).where(db.records.c.resource.in_(metadata_resources))).mappings()]
    backup['batchExport'] = dict(c.execute(select(db.exports).where(db.exports.c.id == BATCH)).mappings().one())
    backup_bytes = gzip.compress(dumps(backup).encode('utf8'))
    backup_hash = hashlib.sha256(backup_bytes).hexdigest()
    backup_file = OUTPUT/'revisions'/ACTION/'before.json.gz'
    if apply:
        backup_file.parent.mkdir(parents=True, exist_ok=True)
        backup_file.write_bytes(backup_bytes)
    kept_orders = [r for r in p['orders'] if r['id'] in p['keepIds']]
    initial_changes = defaultdict(dict)
    for iid, removed in removed_per_inventory.items():
        entries = [r for r in ledger_before if r['inventory_id'] == iid]
        first = entries[0]
        assert first['resource'] == 'inbound-orders' and first['order_sn'].startswith('IB')
        assert first['delta_quantity'] == first['delta_available'] >= removed
        initial_changes[first['record_id']][first['sku']] = first['delta_quantity']-removed
    for rid, quantities in initial_changes.items():
        row = s.get(c, 'inbound-orders', rid)
        items = [{**i, **({'quantity': quantities[i['sku']], 'available_qty': quantities[i['sku']]} if i['sku'] in quantities else {})} for i in row['item_list']]
        s.change(c, 'inbound-orders', rid, {'quantity': sum(i['quantity'] for i in items), 'item_list': items}, s.resize_actor, internal=True)
    removed_entry_ids = {r['id'] for r in removed_entries}
    retained_ledger = [r for r in ledger_before if r['id'] not in removed_entry_ids]
    by_inventory = defaultdict(list)
    for entry in retained_ledger:
        by_inventory[entry['inventory_id']].append(entry)
    for iid, entries in by_inventory.items():
        q, a = 0, 0
        for n, entry in enumerate(entries):
            dq, da = entry['delta_quantity'], entry['delta_available']
            if n == 0 and iid in removed_per_inventory:
                dq -= removed_per_inventory[iid]
                da -= removed_per_inventory[iid]
            changes = {'delta_quantity': dq, 'delta_available': da, 'before_quantity': q,
                       'before_available': a, 'after_quantity': q+dq, 'after_available': a+da}
            assert 0 <= a+da <= q+dq, ('NEGATIVE_REBUILT_LEDGER', entry['id'])
            if any(entry[k] != v for k,v in changes.items()):
                c.execute(update(ledger_table).where(ledger_table.c.id == entry['id']).values(**changes))
                entry.update(changes)
            q, a = q+dq, a+da
        assert q == inventory[iid]['quantity'] and a == inventory[iid]['available']
    c.execute(delete(ledger_table).where(ledger_table.c.id.in_(removed_entry_ids)))
    documents = db.tables['stock_documents']
    c.execute(delete(documents).where(documents.c.resource == 'outbound-orders', documents.c.record_id.in_(outbound_ids)))
    for name in ['sales_shipments', 'sales_workflow']:
        table = db.tables[name]
        c.execute(delete(table).where(table.c.order_id.in_(removed_ids)))
    remove_rows(db, c, 'outbound-orders', outbound_ids)
    remove_rows(db, c, 'finance', [r['id'] for r in p['removedFinance']])
    remove_rows(db, c, 'customer-tickets', [r['id'] for r in p['removedTickets']])
    remove_rows(db, c, 'sales-orders', removed_ids)
    s.resize_product_indexes = {r['sku']:i for i,r in enumerate(s.all(c, 'products'))}
    changed_facts = recompute_facts(s, c, kept_orders, inventory, retained_ledger)
    checks = validate_references(s, c, inventory)
    batch = ApparelBatch(db)
    batch.c = c
    batch.cases = p['batch']['cases']
    batch.missing = p['batch']['summary']['missingMasterFields']
    batch.documents = [{**d, 'text': (OUTPUT/'documents'/d['filename']).read_text('utf8').rstrip('\n')} for d in json.loads((OUTPUT/'documents.json').read_text('utf8'))]
    batch.validate()
    unchanged = ['products', 'inventory', 'purchase-orders', 'sales-returns', 'product-reviews', 'seller-feedback',
                 'shipping-plans', 'supplier-deliveries', 'stock-counts', 'warehouses', 'store-authorizations']
    assert all(before[k] == batch.summary['counts'][k] for k in unchanged)
    report = {'action': ACTION, 'batch': BATCH, 'beforeCounts': before, 'afterCounts': batch.summary['counts'],
              'removedSalesOrders': len(removed_ids), 'removedCustomerTickets': len(p['removedTickets']),
              'removedSalesOutbounds': len(outbound_ids), 'removedSalesReceipts': len(p['removedFinance']),
              'removedStockEntries': len(removed_entry_ids), 'recalculatedFacts': changed_facts,
              'checks': checks, 'backup': str(backup_file), 'backupSha256': backup_hash,
              'keptOrderIds': sorted(p['keepIds']), 'createdAt': now(), 'teachingErpRequests': 0, 'platformApprovalsAutoExecuted': 0}
    if apply:
        s.audit(c, s.resize_actor, 'POST', '/api/local/apparel-resize', {k:v for k,v in report.items() if k != 'keptOrderIds'})
        batch.summary['counts'] = counts(db, c)
        report['afterCounts'] = batch.summary['counts']
        export = {**p['batch'], 'summary': batch.summary, 'latestAdjustment': ACTION}
        c.execute(update(db.exports).where(db.exports.c.id == BATCH).values(data=dumps(export)))
        c.execute(insert(db.exports).values(id=ACTION, data=dumps({'report': report, 'summary': batch.summary}), created_at=now()))
    return batch, report


def reconcile_applied(db, c, payload):
    """Converge derived totals when reapplying this specific resize revision."""
    s = Queries(db)
    s.resize_actor = Security(db).account(c, 1)
    s.resize_product_indexes = {r['sku']:i for i,r in enumerate(s.all(c, 'products'))}
    inventory = {r['id']:r for r in s.all(c, 'inventory')}
    ledger = [unpack(r) for r in c.execute(select(db.tables['stock_ledger']).order_by(db.tables['stock_ledger'].c.id)).mappings()]
    changed = recompute_facts(s, c, s.all(c, 'sales-orders'), inventory, ledger)
    checks = validate_references(s, c, inventory)
    if changed:
        report = payload['report']
        report['reconciledFacts'] = changed
        report['checks'] = checks
        s.audit(c, s.resize_actor, 'POST', '/api/local/apparel-resize/reconcile', {'action': ACTION, 'changedFacts': changed})
        summary = payload['summary']
        summary['counts'] = counts(db, c)
        export = json.loads(c.execute(select(db.exports.c.data).where(db.exports.c.id == BATCH)).scalar_one())
        export['summary'] = summary
        payload['summary'] = summary
        report['afterCounts'] = summary['counts']
        c.execute(update(db.exports).where(db.exports.c.id == BATCH).values(data=dumps(export)))
        c.execute(update(db.exports).where(db.exports.c.id == ACTION).values(data=dumps(payload)))
    return changed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    db = Database()
    assert (db.engine.url.host, db.engine.url.port, db.engine.url.database) == ('127.0.0.1', 13310, 'agent_erp')
    try:
        with db.transaction() as c:
            db.lock(c)
            previous = c.execute(select(db.exports.c.data).where(db.exports.c.id == ACTION)).scalar()
            if previous:
                payload = json.loads(previous)
                report = payload['report']
                assert counts(db, c)['sales-orders'] == TARGET_ORDERS and counts(db, c)['customer-tickets'] == TARGET_TICKETS
                changed = reconcile_applied(db, c, payload) if args.apply else {}
                if changed:
                    (OUTPUT/'manifest.json').write_text(json.dumps(payload['summary'], ensure_ascii=False, indent=2), encoding='utf8')
                    (OUTPUT/'revisions'/ACTION/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
                print(dumps({'alreadyApplied': True, 'counts': report['checks'], 'reconciledFacts': changed}), flush=True)
                return
            batch, report = resize(db, c, args.apply)
            if not args.apply:
                raise PreviewRollback()
    except PreviewRollback:
        pass
    if args.apply:
        batch.write_artifacts(OUTPUT)
    destination = OUTPUT/'revisions'/ACTION/('report.json' if args.apply else 'preview.json')
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    print(dumps({'committed': args.apply, 'checks': report['checks'], 'removedSalesOrders': report['removedSalesOrders'],
                 'removedCustomerTickets': report['removedCustomerTickets'], 'recalculatedFacts': report['recalculatedFacts'],
                 'report': str(destination)}), flush=True)


if __name__ == '__main__':
    main()
