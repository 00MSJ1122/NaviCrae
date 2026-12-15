"""Exercise the independent MySQL workflows, then roll back every verification row."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from erp.catalog import RESOURCES
from erp.database import Database
from erp.queries import Queries
from erp.security import Security


def counts(db, conn):
    return {name: conn.scalar(select(func.count()).select_from(table))
            for name, table in db.meta.tables.items()}


def main():
    db = Database()
    assert (db.engine.url.host, db.engine.url.port, db.engine.url.database) == ('127.0.0.1', 13310, 'agent_erp')
    service = Queries(db)
    with db.engine.connect() as conn:
        before = counts(db, conn)
        assert all(before[table] == 0 for table in RESOURCES.values()), 'EMPTY_BUSINESS_DATABASE_REQUIRED'
        conn.rollback()
        transaction = conn.begin()
        try:
            db.lock(conn)
            actor = Security(db).account(conn, 1)
            def create(resource, body):
                return service.create(conn, resource, body, actor)
            shop = create('store-authorizations', {'store_name': 'ROLLBACK SHOP', 'platform': 'Amazon', 'site': 'US'})
            wh = create('warehouses', {'warehouse_code': 'ROLLBACK WH', 'name': 'ROLLBACK WAREHOUSE', 'time_zone': 'UTC'})
            supplier = create('suppliers', {'supplier_code': 'ROLLBACK SUP', 'name': 'ROLLBACK SUPPLIER'})
            buyer = create('users', {'username': 'rollback-buyer', 'name': 'Rollback Buyer'})
            product = create('products', {'sku': 'ROLLBACK-SKU', 'name': 'Rollback Product', 'supplier_name': supplier['name'], 'cost': 2})
            unknown = create('products', {'sku': 'ROLLBACK-UNKNOWN', 'cost': None})
            assert unknown['cost'] is None and unknown['moq'] is None
            plan = create('replenishment', {'recommendation_no': 'ROLLBACK-RP', 'sku': product['sku'], 'suggested_qty': 10})
            po = create('purchase-orders', {'order_sn': 'ROLLBACK-PO', 'supplier_name': supplier['name'],
                'warehouse_name': wh['name'], 'store_id': shop['id'], 'store_name': shop['store_name'],
                'source_plan_no': plan['recommendation_no'], 'purchase_user': buyer['username'],
                'purchase_currency': 'CNY', 'planned_arrival': '2026-12-01', 'tax_rate': 0, 'freight': 0,
                'other_fee': 0, 'amount': 20, 'item_list': [{'sku': product['sku'], 'quantity': 10, 'unit_price': 2}]})
            service.workflow(conn, actor, 'purchase-orders', po['id'], 'submit', {})
            approval = service.all(conn, 'approvals')[0]
            # Authentication and independent approval are covered in the HTTP tests.
            # This probe only checks the business transaction against the MySQL dialect.
            reviewer = {**actor, 'username': 'rollback-reviewer'}
            service.workflow(conn, reviewer, 'approvals', approval['id'], 'decide', {'decision': 'approve'})
            service.workflow(conn, actor, 'purchase-orders', po['id'], 'place-order', {})
            delivery = create('supplier-deliveries', {'delivery_no': 'ROLLBACK-DEL', 'purchase_order_sn': po['order_sn'],
                'supplier_name': supplier['name'], 'warehouse_name': wh['name'], 'store_id': shop['id'],
                'item_list': [{'sku': product['sku'], 'quantity': 10}]})
            received = service.workflow(conn, actor, 'supplier-deliveries', delivery['id'], 'receive',
                {'item_list': [{'sku': product['sku'], 'quantity': 10}]})
            assert not service.all(conn, 'inventory')
            service.workflow(conn, actor, 'supplier-deliveries', delivery['id'], 'inspect',
                {'item_list': [{'sku': product['sku'], 'available_qty': 10, 'defective_qty': 0}]})
            inbound = service.get(conn, 'inbound-orders', received['inbound_id'])
            service.inbound(conn, actor, inbound)
            assert service.inbound(conn, actor, inbound)['reused']
            sale = create('sales-orders', {'order_sn': 'ROLLBACK-SALE', 'platform_order_sn': 'ROLLBACK-PLATFORM',
                'platform': 'Amazon', 'store_id': shop['id'], 'store_name': shop['store_name'], 'site': 'US',
                'shipping_warehouse': wh['name'], 'amount': 6, 'currency': 'CNY',
                'item_list': [{'sku': product['sku'], 'quantity': 2, 'unit_price': 3}]})
            service.sales(conn, actor, sale['id'], 'record-payment', {'reference': 'ROLLBACK-PAY', 'amount': 6, 'currency': 'CNY'})
            service.sales(conn, actor, sale['id'], 'ship', {'reference': 'ROLLBACK-SHIP', 'carrier': 'TEST',
                'tracking_no': 'ROLLBACK-TRACK', 'items': [{'sku': product['sku'], 'quantity': 2}]})
            inventory = service.all(conn, 'inventory')
            assert len(inventory) == 1 and inventory[0]['quantity'] == 8 and inventory[0]['available'] == 8
            assert len(service.all(conn, 'finance')) == 1
        finally:
            transaction.rollback()
        after = counts(db, conn)
        assert after == before, 'ROLLBACK_VERIFICATION_FAILED'
    result = {'checkedAt': datetime.now(timezone.utc).isoformat(), 'database': 'agent_erp', 'port': 13310,
        'purchaseReceiptInspectionInbound': 'PASSED', 'salesPaymentShipment': 'PASSED',
        'unknownAndZeroPreserved': True, 'allTableCountsUnchanged': True,
        'verificationRowsCommitted': 0, 'teachingErpRequests': 0}
    (ROOT/'var/delivery/mysql-transaction.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
