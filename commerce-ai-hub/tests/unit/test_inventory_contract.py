import pytest
from commerce_hub.foundation.errors import HubError
from commerce_hub.contracts.inventory import validate_inventory_bundle, InventoryQuery


def bundle():
    return {
        "schemaVersion": "inventory-explorer-v1",
        "tenantId": "T",
        "environment": "sandbox",
        "storeIds": ["S"],
        "sourceMode": "fixture",
        "datasetKind": "SYNTHETIC_FIXTURE",
        "stockObservedAt": "2026-09-30T23:59:59+08:00",
        "capturedAt": "2026-10-01T00:00:00+08:00",
        "salesWindow": {"fromDate": "2026-09-01", "toDate": "2026-09-30"},
        "resources": {
            "inventory": {
                "status": "AVAILABLE",
                "coverage": "COMPLETE",
                "records": [
                    {
                        "id": "i",
                        "sku": "A",
                        "storeId": "S",
                        "warehouseId": "W",
                        "stock": "1",
                        "asOf": "2026-09-30T23:59:59+08:00",
                    }
                ],
            }
        },
    }


def test_rejects_private_customer_fields_and_cross_store_rows():
    b = bundle()
    b["resources"]["inventory"]["records"][0]["buyer"] = "not-allowed"
    with pytest.raises(HubError):
        validate_inventory_bundle(b)
    b = bundle()
    b["resources"]["inventory"]["records"][0]["storeId"] = "OTHER"
    with pytest.raises(HubError):
        validate_inventory_bundle(b)


def test_negative_stock_and_naive_inventory_time_are_not_accepted():
    b = bundle()
    b["resources"]["inventory"]["records"][0]["stock"] = "-1"
    with pytest.raises(HubError):
        validate_inventory_bundle(b)
    b = bundle()
    b["resources"]["inventory"]["records"][0]["asOf"] = "2026-09-30 12:00:00"
    with pytest.raises(HubError):
        validate_inventory_bundle(b)


def test_query_is_bounded_and_rejects_invalid_calendar_dates():
    q = InventoryQuery(dateFrom="2026-09-01", dateTo="2026-09-30", colors=["红"], sizes=["M"])
    assert q.forecastDays == 30
    with pytest.raises(ValueError):
        InventoryQuery(dateFrom="2026-02-31", dateTo="2026-03-01")
    with pytest.raises(ValueError):
        InventoryQuery(dateFrom="2025-01-01", dateTo="2026-09-30")


def test_documented_history_day_endpoints_preserve_date_precision():
    b = bundle()
    b['resources']['history'] = {'status': 'AVAILABLE', 'coverage': 'COMPLETE', 'records': [
        {'id': 'h', 'sku': 'A', 'storeId': 'S', 'warehouseId': 'W', 'stock': '0',
         'available': '0', 'unit': 'piece', 'asOf': '2026-09-30'}]}
    assert validate_inventory_bundle(b)['resources']['history']['records'][0]['asOf'] == '2026-09-30'
    b['resources']['history']['records'][0]['asOf'] = '2026-02-31'
    with pytest.raises(HubError):
        validate_inventory_bundle(b)
    b = bundle()
    b['resources']['inventory']['records'][0]['asOf'] = '2026-09-30'
    with pytest.raises(HubError):
        validate_inventory_bundle(b)


def test_nested_customer_object_cannot_hide_inside_product_attribute():
    b = bundle()
    b["resources"]["products"] = {
        "status": "AVAILABLE",
        "coverage": "COMPLETE",
        "records": [
            {"id": "p", "sku": "A", "productId": "P", "productName": "T", "color": {"buyer": "PRIVATE"}}
        ],
    }
    with pytest.raises(HubError):
        validate_inventory_bundle(b)
