"""Supply rules: real data fixtures and hand-calculated business outcomes."""

from copy import deepcopy

import pytest

from commerce_hub.modules.domain.operations.supply import analyze_supply


ASOF = "2026-11-13T12:00:00+08:00"
RESOURCES = (
    "purchaseOrders",
    "transportEvents",
    "documents",
    "receipts",
    "qualityInspections",
    "inventory",
    "transfers",
    "orders",
)


def bundle(**records):
    return {
        "resources": {
            name: {"status": "AVAILABLE", "reason": None, "records": records.get(name, [])}
            for name in RESOURCES
        }
    }


def po(**changes):
    return dict(
        id="p1",
        sku="S1",
        warehouseId="W1",
        orderedQty="10",
        pendingQty="4",
        receivedQty="6",
        eta="2026-11-15T12:00:00+08:00",
        previousEta="2026-11-14T12:00:00+08:00",
        requiredDocuments=[],
        status="OPEN",
        **changes,
    )


def receipt(**changes):
    row = dict(
        id="r1",
        purchaseId="p1",
        sku="S1",
        warehouseId="W1",
        receivedQty="6",
        acceptedQty="4",
        rejectedQty="1",
        pendingInspectionQty="1",
        occurredAt="2026-11-12T10:00:00+08:00",
    )
    return row | changes


def stock(**changes):
    row = dict(
        id="i1",
        sku="S1",
        warehouseId="W1",
        system="ERP",
        asOf=ASOF,
        stock="10",
        reserved="2",
        frozen="1",
        unsellable="1",
        available="6",
        bucketSemantics="DISJOINT",
        unit="piece",
    )
    return row | changes


def codes(result):
    return {f["code"] for f in result["findings"]}


def values(result):
    return {m["code"]: m["value"] for m in result["metrics"]}


def test_latest_valid_eta_and_unfulfilled_sku_order_risk():
    events = [
        dict(
            id="e1",
            purchaseId="p1",
            sku="S1",
            node="PORT",
            occurredAt="2026-11-12T12:00:00+08:00",
            eta="2026-11-17T00:00:00+08:00",
        ),
        dict(
            id="e2",
            purchaseId="p1",
            sku="S1",
            node="CUSTOMS",
            occurredAt="2026-11-13T08:00:00+08:00",
            eta="2026-11-18T00:00:00+08:00",
        ),
    ]
    orders = [
        dict(
            id="o1",
            sku="S1",
            quantity="3",
            allocatedQty="1",
            status="OPEN",
            promisedShipAt="2026-11-16T00:00:00+08:00",
            promisedDeliveryAt="2026-11-19T00:00:00+08:00",
        ),
        dict(
            id="o2",
            sku="S2",
            quantity="3",
            allocatedQty="0",
            status="OPEN",
            promisedShipAt="2026-11-16T00:00:00+08:00",
            promisedDeliveryAt="2026-11-19T00:00:00+08:00",
        ),
    ]
    result = analyze_supply(bundle(purchaseOrders=[po()], transportEvents=events, orders=orders), ASOF)
    assert {"ETA_DELAY", "ORDER_ETA_RISK"} <= codes(result)
    risk = [f for f in result["findings"] if f["code"] == "ORDER_ETA_RISK"]
    assert [f["subjectId"] for f in risk] == ["o1"]
    assert "transportEvents/e2" in risk[0]["evidenceRefs"]


def test_required_documents_need_verified_status():
    purchase = po() | {"requiredDocuments": ["INVOICE", "CUSTOMS", "PACKING"]}
    docs = [
        dict(id="d1", purchaseId="p1", documentType="INVOICE", status="VERIFIED"),
        dict(id="d2", purchaseId="p1", documentType="CUSTOMS", status="PENDING"),
    ]
    result = analyze_supply(bundle(purchaseOrders=[purchase], documents=docs), ASOF)
    assert {"DOCUMENT_MISSING", "DOCUMENT_UNVERIFIED"} <= codes(result)
    assert len([f for f in result["findings"] if f["code"].startswith("DOCUMENT_")]) == 2


def test_deduplicated_receipts_and_distinct_supply_quantities():
    result = analyze_supply(bundle(purchaseOrders=[po()], receipts=[receipt(), receipt()]), ASOF)
    assert values(result)["received_quantity"] == "6"
    assert values(result)["accepted_quantity"] == "4"
    assert values(result)["pending_inspection_quantity"] == "1"
    assert values(result)["net_unreceived_supply"] == "4"
    assert "SHORT_RECEIPT" not in codes(result)


@pytest.mark.parametrize("completed", ["CLOSED", "RECEIVED_COMPLETE"])
def test_short_receipt_requires_completed_purchase(completed):
    result = analyze_supply(bundle(purchaseOrders=[po() | {"status": completed}], receipts=[receipt()]), ASOF)
    assert "SHORT_RECEIPT" in codes(result)


def test_final_receipt_allows_short_receipt():
    result = analyze_supply(bundle(purchaseOrders=[po()], receipts=[receipt(final=True)]), ASOF)
    assert "SHORT_RECEIPT" in codes(result)


def test_over_receipt_never_creates_negative_unreceived_supply():
    result = analyze_supply(
        bundle(
            purchaseOrders=[po()],
            receipts=[receipt(receivedQty="11", acceptedQty="9", rejectedQty="1", pendingInspectionQty="1")],
        ),
        ASOF,
    )
    assert "OVER_RECEIPT" in codes(result)
    assert values(result)["net_unreceived_supply"] == "0"


def test_conflicting_receipt_ids_are_excluded_from_metrics():
    result = analyze_supply(
        bundle(purchaseOrders=[po()], receipts=[receipt(), receipt(receivedQty="7")]), ASOF
    )
    assert "DUPLICATE_ID_CONFLICT" in codes(result)
    assert values(result)["received_quantity"] is None
    assert values(result)["net_unreceived_supply"] is None
    assert {s["code"]: s["status"] for s in result["stages"]}["09"] == "PARTIAL"


def test_quality_and_receipt_quantity_contradictions():
    quality = dict(id="q1", receiptId="r1", sku="S1", inspectedQty="7", defectiveQty="8", status="DONE")
    result = analyze_supply(bundle(receipts=[receipt(acceptedQty="8")], qualityInspections=[quality]), ASOF)
    assert {"RECEIPT_QUANTITY_CONFLICT", "QUALITY_QUANTITY_CONFLICT"} <= codes(result)


def test_future_receipts_and_transport_are_excluded():
    future = "2026-11-14T00:00:00+08:00"
    event = dict(
        id="e1", purchaseId="p1", sku="S1", node="PORT", occurredAt=future, eta="2026-12-01T00:00:00+08:00"
    )
    result = analyze_supply(
        bundle(purchaseOrders=[po()], receipts=[receipt(occurredAt=future)], transportEvents=[event]), ASOF
    )
    assert "FUTURE_EVENT" in codes(result)
    assert values(result)["received_quantity"] == "0"
    delay = next(f for f in result["findings"] if f["code"] == "ETA_DELAY")
    assert "transportEvents/e1" not in delay["evidenceRefs"]


def test_inventory_disjoint_bucket_conflict_and_cross_system_difference():
    result = analyze_supply(bundle(inventory=[stock(), stock(id="i2", system="WMS", available="7")]), ASOF)
    assert {"INVENTORY_BUCKET_CONFLICT", "INVENTORY_SYSTEM_DIFFERENCE"} <= codes(result)


@pytest.mark.parametrize(
    "changes",
    [dict(warehouseId="W2"), dict(asOf="2026-11-12T12:00:00+08:00"), dict(unit="box"), dict(sku="S2")],
)
def test_inventory_comparison_requires_same_scope(changes):
    result = analyze_supply(
        bundle(inventory=[stock(), stock(id="i2", system="WMS", stock="11", available="7", **changes)]), ASOF
    )
    assert "INVENTORY_SYSTEM_DIFFERENCE" not in codes(result)


@pytest.mark.parametrize("semantics", ["OVERLAPPING", "UNKNOWN"])
def test_ambiguous_bucket_semantics_cannot_assert_inventory_identity(semantics):
    result = analyze_supply(bundle(inventory=[stock(bucketSemantics=semantics, stock="99")]), ASOF)
    assert "INVENTORY_BUCKET_CONFLICT" not in codes(result)
    assert any(g["resource"] == "inventory" for g in result["gaps"])


def test_transfer_in_transit_separate_from_sellable_inventory():
    transfer = dict(
        id="t1",
        sku="S1",
        fromWarehouseId="W1",
        toWarehouseId="W2",
        quantity="5",
        dispatchedQty="4",
        receivedQty="1",
        status="IN_TRANSIT",
    )
    result = analyze_supply(
        bundle(inventory=[stock(), stock(id="i2", warehouseId="W2")], transfers=[transfer]), ASOF
    )
    assert values(result)["transfer_in_transit"] == "3"
    assert values(result)["inventory_available"] == "12"


def test_missing_resource_is_unavailable_instead_of_zero():
    result = analyze_supply({"resources": {}}, ASOF)
    assert all(s["status"] == "UNAVAILABLE" for s in result["stages"])
    assert values(result)["received_quantity"] is None
    assert values(result)["transfer_in_transit"] is None
    assert {g["resource"] for g in result["gaps"]} == set(RESOURCES)


def test_missing_quantity_is_a_gap_not_zero():
    row = receipt()
    del row["acceptedQty"]
    result = analyze_supply(bundle(receipts=[row]), ASOF)
    assert any("acceptedQty" in g["reason"] for g in result["gaps"])
    assert values(result)["accepted_quantity"] is None


def test_decimal_exactness_and_multiple_receipts_per_purchase_sku():
    result = analyze_supply(
        bundle(
            purchaseOrders=[po() | {"orderedQty": "1", "pendingQty": "0.7", "receivedQty": "0.3"}],
            receipts=[
                receipt(receivedQty="0.1", acceptedQty="0.1", rejectedQty="0", pendingInspectionQty="0"),
                receipt(
                    id="r2", receivedQty="0.2", acceptedQty="0.2", rejectedQty="0", pendingInspectionQty="0"
                ),
            ],
        ),
        ASOF,
    )
    assert values(result)["received_quantity"] == "0.3"
    assert values(result)["net_unreceived_supply"] == "0.7"


def test_output_protocol_is_deterministic_and_input_unmodified():
    data = bundle(purchaseOrders=[po()], receipts=[receipt()], inventory=[stock()])
    before = deepcopy(data)
    result = analyze_supply(data, ASOF)
    assert data == before
    assert set(result) == {"findings", "metrics", "gaps", "suggestions", "stages"}
    for f in result["findings"]:
        assert set(f) == {
            "code",
            "stage",
            "severity",
            "subjectType",
            "subjectId",
            "sku",
            "warehouseId",
            "message",
            "evidenceRefs",
        }
        assert all(isinstance(ref, str) and "/" in ref for ref in f["evidenceRefs"])
    for resource in data["resources"].values():
        resource["records"].reverse()
    assert analyze_supply(data, ASOF) == result


def test_open_allocated_order_is_not_treated_as_fulfilled():
    order = dict(
        id="o1",
        sku="S1",
        quantity="2",
        allocatedQty="2",
        status="OPEN",
        promisedShipAt="2026-11-14T00:00:00+08:00",
        promisedDeliveryAt="2026-11-15T00:00:00+08:00",
    )
    result = analyze_supply(bundle(purchaseOrders=[po()], orders=[order]), ASOF)
    assert "ORDER_ETA_RISK" in codes(result)


def test_multiple_quality_rows_cannot_exceed_actual_receipt():
    quality = [
        dict(id="q1", receiptId="r1", sku="S1", inspectedQty="4", defectiveQty="0", status="DONE"),
        dict(id="q2", receiptId="r1", sku="S1", inspectedQty="3", defectiveQty="0", status="DONE"),
    ]
    result = analyze_supply(bundle(receipts=[receipt()], qualityInspections=quality), ASOF)
    assert "QUALITY_QUANTITY_CONFLICT" in codes(result)


def test_missing_inventory_unit_prevents_bucket_identity_and_total():
    row = stock(stock="99")
    del row["unit"]
    result = analyze_supply(bundle(inventory=[row]), ASOF)
    assert "INVENTORY_BUCKET_CONFLICT" not in codes(result)
    assert values(result)["inventory_available"] is None
    assert any("unit" in g["reason"] for g in result["gaps"])


def test_receipt_mismatched_purchase_scope_is_reported():
    result = analyze_supply(bundle(purchaseOrders=[po()], receipts=[receipt(sku="S2")]), ASOF)
    assert "RECEIPT_REFERENCE_CONFLICT" in codes(result)
    assert values(result)["net_unreceived_supply"] is None


def test_missing_purchase_sku_cannot_derive_net_supply():
    purchase = po()
    del purchase["sku"]
    result = analyze_supply(bundle(purchaseOrders=[purchase], receipts=[receipt()]), ASOF)
    assert values(result)["net_unreceived_supply"] is None


def test_unavailable_receipts_are_not_replaced_with_purchase_received_qty():
    data = bundle(purchaseOrders=[po()])
    data["resources"]["receipts"] = dict(status="UNAVAILABLE", reason="feed unavailable", records=[])
    result = analyze_supply(data, ASOF)
    assert values(result)["received_quantity"] is None
    assert values(result)["net_unreceived_supply"] is None
    assert "SHORT_RECEIPT" not in codes(result)


def test_inventory_multiple_snapshots_and_systems_not_added_together():
    result = analyze_supply(
        bundle(
            inventory=[
                stock(),
                stock(id="i2", system="WMS"),
                stock(id="i3", asOf="2026-11-12T12:00:00+08:00", available="5", stock="9"),
            ]
        ),
        ASOF,
    )
    assert values(result)["inventory_available"] == "6"


def test_negative_transfer_balance_is_not_exposed_as_supply():
    transfer = dict(
        id="t1",
        sku="S1",
        fromWarehouseId="W1",
        toWarehouseId="W2",
        quantity="5",
        dispatchedQty="2",
        receivedQty="3",
        status="IN_TRANSIT",
    )
    result = analyze_supply(bundle(transfers=[transfer]), ASOF)
    assert "TRANSFER_QUANTITY_CONFLICT" in codes(result)
    assert values(result)["transfer_in_transit"] is None


def test_future_only_inventory_snapshot_is_unknown_instead_of_zero():
    result = analyze_supply(bundle(inventory=[stock(asOf="2026-11-14T12:00:00+08:00")]), ASOF)
    assert values(result)["inventory_available"] is None
    assert any(g["resource"] == "inventory" for g in result["gaps"])


@pytest.mark.parametrize("field", ["sku", "warehouseId", "unit", "asOf", "system"])
def test_unidentified_inventory_row_makes_inventory_total_unknown(field):
    row = stock()
    del row[field]
    result = analyze_supply(bundle(inventory=[row]), ASOF)
    assert values(result)["inventory_available"] is None
    assert any(field in g["reason"] for g in result["gaps"])


def test_same_system_same_snapshot_conflicting_ids_cannot_choose_arbitrarily():
    data = bundle(inventory=[stock(), stock(id="i2", stock="11", available="7")])
    result = analyze_supply(data, ASOF)
    assert "INVENTORY_SNAPSHOT_CONFLICT" in codes(result)
    assert values(result)["inventory_available"] is None
    data["resources"]["inventory"]["records"].reverse()
    assert analyze_supply(data, ASOF) == result


def test_defective_quality_quantity_conflicts_with_fully_accepted_receipt():
    quality = dict(id="q1", receiptId="r1", sku="S1", inspectedQty="10", defectiveQty="10", status="DONE")
    result = analyze_supply(
        bundle(
            receipts=[receipt(receivedQty="10", acceptedQty="10", rejectedQty="0", pendingInspectionQty="0")],
            qualityInspections=[quality],
        ),
        ASOF,
    )
    assert "QUALITY_QUANTITY_CONFLICT" in codes(result)


def test_partial_resource_coverage_prevents_complete_stage():
    data = bundle(inventory=[stock()])
    data["resources"]["inventory"]["coverage"] = "PARTIAL"
    result = analyze_supply(data, ASOF)
    assert {s["code"]: s["status"] for s in result["stages"]}["10"] == "PARTIAL"
    assert any(g["resource"] == "inventory" for g in result["gaps"])
