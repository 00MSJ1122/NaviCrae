"""Read-only inventory of dependencies before resizing the owner's apparel data."""
import json
from pathlib import Path
import sys

from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from erp.catalog import RESOURCES
from erp.database import Database, unpack
from erp.queries import Queries


def main():
    db = Database()
    assert (db.engine.url.host, db.engine.url.port, db.engine.url.database) == ('127.0.0.1', 13310, 'agent_erp')
    s = Queries(db)
    with db.engine.connect() as c:
        orders = s.all(c, 'sales-orders')
        outbounds = s.all(c, 'outbound-orders')
        inv = {r['id']: r for r in s.all(c, 'inventory')}
        ledger = [unpack(r) for r in c.execute(select(db.tables['stock_ledger'])).mappings()]
        outbound_ids = {r['id'] for r in outbounds if r.get('sales_order_id')}
        sale_ledger = [r for r in ledger if r['resource'] == 'outbound-orders' and r['record_id'] in outbound_ids]
        nonopening = [r for r in sale_ledger if not inv[r['inventory_id']]['order_sn'].startswith('IB')]
        report = {
            'counts': {r: c.scalar(select(func.count()).select_from(db.tables[t])) for r, t in RESOURCES.items()},
            'supportingTables': {name: c.scalar(select(func.count()).select_from(db.tables[name])) for name in
                ['sales_shipments', 'sales_workflow', 'stock_documents', 'stock_ledger', 'sales_return_events']},
            'salesStates': {state: sum(r.get('workflow_state') == state for r in orders)
                for state in sorted({str(r.get('workflow_state')) for r in orders})},
            'salesStockEntries': len(sale_ledger), 'salesUseNonOpeningStock': len(nonopening),
            'orderIdSample': [{k: r.get(k) for k in ['id', 'order_sn', 'store_id', 'workflow_state', 'outbound_id']} for r in orders[-4:]],
            'reviewReferenceSample': [{k:r.get(k) for k in ['id', 'source_record_key']} for r in s.all(c, 'product-reviews')[:2]],
            'batchIds': list(c.scalars(select(db.exports.c.id))),
            'idempotencyReceipts': c.scalar(select(func.count()).select_from(db.keys)),
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
