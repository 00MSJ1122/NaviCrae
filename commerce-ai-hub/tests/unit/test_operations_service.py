"""Pure domain scenarios: each assertion catches a wrong business inference."""

from copy import deepcopy
from importlib import import_module, util

import pytest


ASOF = "2026-11-13T12:00:00+00:00"
OLD = "2026-11-09T10:00:00+00:00"
NAMES = "orders allocations packages outbounds trackingEvents tickets returns refunds voices cohorts".split()


def bundle(**rows):
    # Standard shipment fixtures contain their linked packages. Explicit [] tests missing links.
    if "packages" not in rows:
        packages = {}
        for shipment in rows.get("outbounds", []):
            pid = shipment.get("packageId")
            packages.setdefault(
                pid,
                dict(
                    id=pid,
                    orderId=shipment.get("orderId"),
                    sku=shipment.get("sku"),
                    quantity="10",
                    shippedQty="10",
                    status="SHIPPED",
                ),
            )
        rows["packages"] = list(packages.values())
    return {
        "resources": {
            n: {"status": "AVAILABLE", "coverage": "COMPLETE", "records": rows.get(n, [])} for n in NAMES
        }
    }


def run(data, service=False):
    name = "commerce_hub.modules.domain.operations." + ("service" if service else "fulfillment")
    assert util.find_spec(name) is not None, "Pure operations rules are not implemented"
    return getattr(import_module(name), "analyze_service" if service else "analyze_fulfillment")(data, ASOF)


def metric(result, code):
    return next(m["value"] for m in result["metrics"] if m["code"] == code)


def codes(result):
    return {f["code"] for f in result["findings"]}


def order(**kw):
    return (
        dict(
            id="o",
            sku="A",
            quantity="10",
            allocatedQty="10",
            status="OPEN",
            promisedShipAt=OLD,
            promisedDeliveryAt=OLD,
            currency="USD",
        )
        | kw
    )


def outbound(identity="x", **kw):
    return (
        dict(
            id=identity,
            orderId="o",
            packageId="p",
            sku="A",
            warehouseId="w",
            quantity="4",
            occurredAt=OLD,
            status="SHIPPED",
        )
        | kw
    )


def ret(**kw):
    return (
        dict(
            id="r",
            orderId="o",
            sku="A",
            requestedQty="2",
            receivedQty="1",
            authorizedAmount="10",
            currency="USD",
            status="OPEN",
        )
        | kw
    )


def refund(identity="f", **kw):
    return dict(id=identity, returnId="r", orderId="o", amount="10", currency="USD", status="SUCCEEDED") | kw


def voice(identity="v", **kw):
    return (
        dict(
            id=identity,
            sourceId=identity,
            caseId="case",
            orderId="o",
            sku="A",
            category="QUALITY",
            issue="DEFECT",
            occurredAt=OLD,
            status="OPEN",
        )
        | kw
    )


def test_missing_sources_are_unavailable():
    result = run({})
    assert {s["status"] for s in result["stages"]} == {"UNAVAILABLE"}
    assert metric(result, "shipped_quantity") is None


def test_complete_empty_is_zero_and_complete():
    result = run(bundle())
    assert metric(result, "shipped_quantity") == "0"
    assert {s["status"] for s in result["stages"]} == {"COMPLETE"}


@pytest.mark.parametrize("blank_reference", ["", "   ", "\t"])
def test_review_round3_blank_tracking_references_make_uncertainty_unscoped(blank_reference):
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound(quantity="10")],
            trackingEvents=[
                dict(id="old", orderId="o", packageId="p", occurredAt=OLD, status="IN_TRANSIT"),
                dict(
                    id="bad",
                    orderId=blank_reference,
                    packageId=blank_reference,
                    occurredAt=None,
                    status="DELIVERED",
                ),
            ],
            tickets=[dict(id="ti", orderId="o", category="DELIVERY", status="OPEN", occurredAt=OLD)],
        )
    )
    assert "LOGISTICS_STALLED" not in codes(result)
    assert "DELIVERY_OVERDUE" not in codes(result)
    assert not any(s["code"] == "DRAFT_DELIVERY_TICKET" for s in result["suggestions"])
    assert any(g["resource"] == "trackingEvents" for g in result["gaps"])


def test_partial_source_cannot_prove_shipped_total():
    data = bundle()
    data["resources"]["outbounds"]["coverage"] = "PARTIAL"
    assert metric(run(data), "shipped_quantity") is None


def test_multipackage_partial_shipment_is_not_order_complete():
    result = run(
        bundle(
            orders=[order()],
            packages=[dict(id="p", orderId="o", sku="A", quantity="10", shippedQty="4", status="SHIPPED")],
            outbounds=[outbound()],
        )
    )
    assert "SHIPMENT_OVERDUE" in codes(result)
    assert metric(result, "unshipped_quantity") == "6"


def test_multi_sku_does_not_pay_down_another_line():
    result = run(
        bundle(
            orders=[order(), order(id="o2", sku="B")],
            outbounds=[
                outbound(quantity="10"),
                outbound("b", orderId="o2", sku="B", packageId="pb", quantity="2"),
            ],
        )
    )
    assert metric(result, "unshipped_quantity") == "8"
    assert {f["sku"] for f in result["findings"] if f["code"] == "SHIPMENT_OVERDUE"} == {"B"}


def test_identical_duplicate_does_not_double_shipped_quantity():
    assert (
        metric(run(bundle(orders=[order()], outbounds=[outbound(), outbound()])), "shipped_quantity") == "4"
    )


def test_conflicting_duplicate_makes_total_unknown():
    result = run(bundle(orders=[order()], outbounds=[outbound(), outbound(quantity="7")]))
    assert "DUPLICATE_ID_CONFLICT" in codes(result)
    assert metric(result, "shipped_quantity") is None


def test_future_shipment_is_excluded():
    result = run(bundle(orders=[order()], outbounds=[outbound(occurredAt="2026-11-14T00:00:00Z")]))
    assert metric(result, "shipped_quantity") == "0"
    assert "FUTURE_EVENT" in codes(result)


def test_missing_quantity_is_unknown_not_zero():
    assert (
        metric(run(bundle(orders=[order()], outbounds=[outbound(quantity=None)])), "shipped_quantity") is None
    )


def test_unshipped_order_is_not_logistics_stalled():
    assert "LOGISTICS_STALLED" not in codes(run(bundle(orders=[order()])))


def test_latest_logistics_event_controls_stall_clock():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound()],
            trackingEvents=[
                dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="IN_TRANSIT"),
                dict(
                    id="t2",
                    orderId="o",
                    packageId="p",
                    occurredAt="2026-11-13T11:00:00Z",
                    status="IN_TRANSIT",
                ),
            ],
        )
    )
    assert "LOGISTICS_STALLED" not in codes(result)


def test_duplicate_event_does_not_reset_stall_clock():
    event = dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="IN_TRANSIT")
    assert "LOGISTICS_STALLED" in codes(
        run(bundle(orders=[order()], outbounds=[outbound()], trackingEvents=[event, event]))
    )


def test_warehouse_receipt_is_not_delivery():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound()],
            trackingEvents=[
                dict(
                    id="t",
                    orderId="o",
                    packageId="p",
                    occurredAt=OLD,
                    status="WAREHOUSE_RECEIVED",
                    receivedAt=OLD,
                )
            ],
        )
    )
    assert "DELIVERY_OVERDUE" in codes(result)


def test_delivered_with_open_chaser_only_reports_conflict():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound(quantity="10")],
            trackingEvents=[dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="DELIVERED")],
            tickets=[dict(id="tix", orderId="o", category="DELIVERY", status="OPEN", occurredAt=OLD)],
        )
    )
    assert "DELIVERY_STATUS_CONFLICT" in codes(result)
    assert "DELIVERY_OVERDUE" not in codes(result)
    assert not any(s["code"] == "DRAFT_DELIVERY_TICKET" for s in result["suggestions"])


def test_missing_promise_does_not_invent_overdue():
    row = order()
    row["promisedShipAt"] = None
    result = run(bundle(orders=[row]))
    assert "SHIPMENT_OVERDUE" not in codes(result)
    assert result["gaps"]


def test_ticket_draft_requires_open_chaser_and_exception():
    event = dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="EXCEPTION")
    ticket = dict(id="ti", orderId="o", category="DELIVERY", status="OPEN", occurredAt=OLD)
    result = run(
        bundle(orders=[order()], outbounds=[outbound()], trackingEvents=[event], tickets=[ticket, ticket])
    )
    assert sum(s["code"] == "DRAFT_DELIVERY_TICKET" for s in result["suggestions"]) == 1
    assert not any(
        s["code"] == "DRAFT_DELIVERY_TICKET"
        for s in run(bundle(orders=[order()], outbounds=[outbound()], trackingEvents=[event]))["suggestions"]
    )


@pytest.mark.parametrize("status,want", [("SUCCEEDED", "10"), ("FAILED", "0"), ("CANCELLED", "0")])
def test_only_successful_refunds_count(status, want):
    assert (
        metric(
            run(bundle(orders=[order()], returns=[ret()], refunds=[refund(status=status)]), True),
            "refund_net:USD",
        )
        == want
    )


def test_reversal_only_counts_once():
    rows = [
        refund(),
        refund("rev", status="REVERSED", reversesId="f"),
        refund("rev2", status="REVERSED", reversesId="f"),
    ]
    result = run(bundle(orders=[order()], returns=[ret()], refunds=rows), True)
    assert metric(result, "refund_net:USD") == "0"
    assert "REFUND_REVERSAL_CONFLICT" in codes(result)


def test_orphan_reversal_cannot_create_negative_money():
    result = run(
        bundle(orders=[order()], returns=[ret()], refunds=[refund(status="REVERSED", reversesId="missing")]),
        True,
    )
    assert metric(result, "refund_net:USD") is None
    assert "REFUND_REVERSAL_CONFLICT" in codes(result)


def test_currency_mismatch_is_unknown():
    result = run(bundle(orders=[order()], returns=[ret()], refunds=[refund(currency="EUR")]), True)
    assert "REFUND_CURRENCY_CONFLICT" in codes(result)
    assert metric(result, "refund_net:EUR") is None


def test_missing_refund_amount_is_unknown():
    assert (
        metric(
            run(bundle(orders=[order()], returns=[ret()], refunds=[refund(amount=None)]), True),
            "refund_net:USD",
        )
        is None
    )


def test_receipt_over_requested_is_conflict_without_status_inference():
    result = run(bundle(orders=[order()], returns=[ret(receivedQty="3")], refunds=[refund()]), True)
    assert "RETURN_QUANTITY_CONFLICT" in codes(result)
    assert metric(result, "return_received_quantity") == "3"


def test_unlinked_refund_does_not_infer_same_store_order():
    result = run(bundle(returns=[ret()], refunds=[refund()]), True)
    assert metric(result, "refund_net:USD") is None
    assert "ORPHAN_REFERENCE" in codes(result)


def test_voc_source_then_case_dedupe_preserves_raw_count():
    result = run(bundle(voices=[voice(), voice("v2", sourceId="v"), voice("v3")]), True)
    assert metric(result, "voc_raw_count") == "3"
    assert metric(result, "voc_deduplicated_count") == "1"
    assert any(s["code"] == "REVIEW_REPLENISHMENT_QUALITY" for s in result["suggestions"])


def test_quality_rate_requires_mature_matching_sku_denominator():
    cohorts = [
        dict(id="c", sku="A", maturedOrders="20", qualityComplaints="2", matureAt=OLD),
        dict(id="b", sku="B", maturedOrders="1000", qualityComplaints="1", matureAt=OLD),
    ]
    result = run(bundle(voices=[voice()], cohorts=cohorts), True)
    assert metric(result, "quality_complaint_rate:A") == "0.1"


def test_future_cohort_does_not_create_denominator():
    result = run(
        bundle(
            voices=[voice()],
            cohorts=[
                dict(
                    id="c",
                    sku="A",
                    maturedOrders="20",
                    qualityComplaints="2",
                    matureAt="2026-11-20T00:00:00Z",
                )
            ],
        ),
        True,
    )
    assert metric(result, "quality_complaint_rate:A") is None


def test_no_cohort_keeps_complaint_count_without_rate():
    result = run(bundle(voices=[voice()]), True)
    assert metric(result, "quality_complaints:A") == "1"
    assert metric(result, "quality_complaint_rate:A") is None


def test_pure_stable_and_stage_separation():
    data = bundle(orders=[order()], voices=[voice()])
    before = deepcopy(data)
    assert run(data) == run(data)
    assert data == before
    assert {s["code"] for s in run(data)["stages"]} == {"11", "12"}
    assert {s["code"] for s in run(data, True)["stages"]} == {"13"}


def test_raw_voc_count_preserves_identical_import_rows():
    result = run(bundle(voices=[voice(), voice()]), True)
    assert metric(result, "voc_raw_count") == "2"
    assert metric(result, "voc_deduplicated_count") == "1"


def test_future_refund_with_optional_fact_time_is_not_success():
    result = run(
        bundle(orders=[order()], returns=[ret()], refunds=[refund(occurredAt="2026-11-14T00:00:00Z")]), True
    )
    assert metric(result, "refund_net:USD") == "0"
    assert "FUTURE_EVENT" in codes(result)


def test_explicit_cross_store_refund_is_excluded():
    data = bundle(orders=[order()], returns=[ret()], refunds=[refund(storeId="other")])
    data["storeId"] = "here"
    result = run(data, True)
    assert metric(result, "refund_net:USD") is None
    assert result["gaps"]


def test_delivered_one_package_does_not_complete_another():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound(), outbound("x2", packageId="p2", quantity="6")],
            trackingEvents=[dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="DELIVERED")],
        )
    )
    assert "DELIVERY_OVERDUE" in codes(result)
    assert any("p2" in g["reason"] for g in result["gaps"])


def test_delivered_partial_shipment_does_not_complete_order():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound()],
            trackingEvents=[dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="DELIVERED")],
            tickets=[dict(id="ti", orderId="o", category="DELIVERY", status="OPEN", occurredAt=OLD)],
        )
    )
    assert "DELIVERY_STATUS_CONFLICT" not in codes(result)
    assert "SHIPMENT_OVERDUE" in codes(result)


def test_refund_over_authorization_is_reported():
    result = run(bundle(orders=[order()], returns=[ret()], refunds=[refund(amount="10.01")]), True)
    assert "REFUND_AUTHORIZATION_EXCEEDED" in codes(result)


def test_decimal_quantities_do_not_accumulate_binary_error():
    result = run(
        bundle(
            orders=[order(quantity="0.3")],
            outbounds=[outbound(quantity="0.1"), outbound("x2", quantity="0.2")],
        )
    )
    assert metric(result, "unshipped_quantity") == "0"


def test_missing_refund_currency_does_not_report_zero_known_currency():
    result = run(bundle(orders=[order()], returns=[ret()], refunds=[refund(currency=None)]), True)
    assert metric(result, "refund_net:USD") is None


def test_conflicting_voice_id_makes_voc_count_unknown():
    result = run(bundle(voices=[voice(), voice(issue="DAMAGED")]), True)
    assert metric(result, "voc_deduplicated_count") is None
    assert "DUPLICATE_ID_CONFLICT" in codes(result)


def test_future_tracking_does_not_reset_old_stall():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound()],
            trackingEvents=[
                dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="IN_TRANSIT"),
                dict(
                    id="future",
                    orderId="o",
                    packageId="p",
                    occurredAt="2026-11-14T00:00:00Z",
                    status="DELIVERED",
                ),
            ],
        )
    )
    assert "LOGISTICS_STALLED" in codes(result)


def test_closed_chaser_does_not_create_draft():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound()],
            trackingEvents=[dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="EXCEPTION")],
            tickets=[dict(id="ti", orderId="o", category="DELIVERY", status="RESOLVED", occurredAt=OLD)],
        )
    )
    assert not any(s["code"] == "DRAFT_DELIVERY_TICKET" for s in result["suggestions"])


def test_missing_return_receipt_is_unknown_even_if_refunded():
    result = run(bundle(orders=[order()], returns=[ret(receivedQty=None)], refunds=[refund()]), True)
    assert metric(result, "return_received_quantity") is None


def test_voicing_fallback_deduplicates_without_case_id():
    result = run(bundle(voices=[voice(caseId=None), voice("v2", caseId=None)]), True)
    assert metric(result, "voc_deduplicated_count") == "1"


def test_reordered_records_produce_identical_results():
    first, second = voice(), voice("v2", caseId="different", issue="DAMAGED")
    assert run(bundle(voices=[first, second]), True) == run(bundle(voices=[second, first]), True)


def test_conflicting_simultaneous_tracking_cannot_establish_delivery():
    events = [
        dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="EXCEPTION"),
        dict(id="z", orderId="o", packageId="p", occurredAt=OLD, status="DELIVERED"),
    ]
    result = run(bundle(orders=[order()], outbounds=[outbound(quantity="10")], trackingEvents=events))
    assert "TRACKING_STATUS_CONFLICT" in codes(result)
    assert result["gaps"]


def test_unavailable_tracking_cannot_prove_delivery_overdue():
    data = bundle(orders=[order()], outbounds=[outbound(quantity="10")])
    data["resources"]["trackingEvents"] = {"status": "UNAVAILABLE", "reason": "not connected", "records": []}
    result = run(data)
    assert "DELIVERY_OVERDUE" not in codes(result)
    assert any(g["resource"] == "trackingEvents" for g in result["gaps"])


def test_quality_rate_cannot_mix_conflicting_cohort_versions():
    first = dict(id="c", sku="A", maturedOrders="20", qualityComplaints="2", matureAt=OLD)
    result = run(bundle(voices=[voice()], cohorts=[first, first | {"maturedOrders": "30"}]), True)
    assert metric(result, "quality_complaint_rate:A") is None


def test_review_round1_outbound_package_must_belong_to_order_and_sku():
    result = run(
        bundle(
            orders=[order(), order(id="o2", sku="B")],
            packages=[dict(id="p", orderId="o2", sku="B", quantity="10", shippedQty="10", status="SHIPPED")],
            outbounds=[outbound(quantity="10")],
            trackingEvents=[dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="DELIVERED")],
            tickets=[dict(id="ti", orderId="o", category="DELIVERY", status="OPEN", occurredAt=OLD)],
        )
    )
    assert metric(result, "shipped_quantity") is None
    assert "PACKAGE_REFERENCE_CONFLICT" in codes(result)
    assert "DELIVERY_STATUS_CONFLICT" not in codes(result)


@pytest.mark.parametrize("status", ["DELIVERED", "IN_TRANSIT"])
def test_review_round1_tracking_before_outbound_is_time_conflict(status):
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound(quantity="10", occurredAt="2026-11-13T11:00:00Z")],
            trackingEvents=[dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status=status)],
            tickets=[dict(id="ti", orderId="o", category="DELIVERY", status="OPEN", occurredAt=OLD)],
        )
    )
    assert "TRACKING_TIME_CONFLICT" in codes(result)
    assert not {"LOGISTICS_STALLED", "DELIVERY_STATUS_CONFLICT", "DELIVERY_OVERDUE"} & codes(result)
    assert not any(s["code"] == "DRAFT_DELIVERY_TICKET" for s in result["suggestions"])


def test_review_round1_conflicting_newest_id_does_not_fallback_to_old_stall():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound(quantity="10")],
            trackingEvents=[
                dict(id="old", orderId="o", packageId="p", occurredAt=OLD, status="IN_TRANSIT"),
                dict(
                    id="new",
                    orderId="o",
                    packageId="p",
                    occurredAt="2026-11-13T11:00:00Z",
                    status="DELIVERED",
                ),
                dict(
                    id="new",
                    orderId="o",
                    packageId="p",
                    occurredAt="2026-11-13T11:00:00Z",
                    status="EXCEPTION",
                ),
            ],
            tickets=[dict(id="ti", orderId="o", category="DELIVERY", status="OPEN", occurredAt=OLD)],
        )
    )
    assert "DUPLICATE_ID_CONFLICT" in codes(result)
    assert "LOGISTICS_STALLED" not in codes(result)
    assert not any(s["code"] == "DRAFT_DELIVERY_TICKET" for s in result["suggestions"])


@pytest.mark.parametrize("identity_key", ["sourceId", "caseId"])
def test_review_round1_conflicting_voc_dedup_retains_quality_risk(identity_key):
    first = voice("a", sourceId="source-a", caseId="case-a", category="DELIVERY", issue="LATE")
    second = voice("z", sourceId="source-z", caseId="case-z", category="QUALITY", issue="DEFECT")
    first[identity_key] = second[identity_key] = "shared"
    for records in ([first, second], [first | {"id": "z"}, second | {"id": "a"}]):
        result = run(bundle(voices=records), True)
        assert "VOC_IDENTITY_CONFLICT" in codes(result)
        assert metric(result, "voc_deduplicated_count") is None
        assert metric(result, "quality_complaints:A") is None
        assert any(
            s["code"] == "REVIEW_REPLENISHMENT_QUALITY" and s["subjectId"] == "A"
            for s in result["suggestions"]
        )


def test_future_tickets_cannot_authorize_draft():
    result = run(
        bundle(
            orders=[order()],
            outbounds=[outbound()],
            trackingEvents=[dict(id="t", orderId="o", packageId="p", occurredAt=OLD, status="EXCEPTION")],
            tickets=[
                dict(
                    id="ti",
                    orderId="o",
                    category="DELIVERY",
                    status="OPEN",
                    occurredAt="2026-11-14T00:00:00Z",
                )
            ],
        )
    )
    assert not any(s["code"] == "DRAFT_DELIVERY_TICKET" for s in result["suggestions"])


@pytest.mark.parametrize("independent_order", [True, False])
def test_review_round2_tracking_uncertainty_does_not_hide_other_parcel_exception(independent_order):
    other_oid = "o2" if independent_order else "o"
    orders = [order()] + ([order(id="o2")] if independent_order else [])
    events = [
        dict(id="old", orderId="o", packageId="p", occurredAt=OLD, status="IN_TRANSIT"),
        dict(id="bad", orderId="o", packageId="p", occurredAt="2026-11-13T11:00:00Z", status="DELIVERED"),
        dict(id="bad", orderId="o", packageId="p", occurredAt="2026-11-13T11:00:00Z", status="EXCEPTION"),
        dict(
            id="good",
            orderId=other_oid,
            packageId="p2",
            occurredAt="2026-11-13T11:00:00Z",
            status="EXCEPTION",
        ),
    ]
    result = run(
        bundle(
            orders=orders,
            outbounds=[
                outbound(quantity="5"),
                outbound("x2", orderId=other_oid, packageId="p2", quantity="5"),
            ],
            trackingEvents=events,
            tickets=[dict(id="ti", orderId=other_oid, category="DELIVERY", status="OPEN", occurredAt=OLD)],
        )
    )
    exceptions = [f for f in result["findings"] if f["code"] == "LOGISTICS_EXCEPTION"]
    assert any(f["subjectId"] == other_oid and "trackingEvents/good" in f["evidenceRefs"] for f in exceptions)
    assert "LOGISTICS_STALLED" not in codes(result)
    assert any(
        s["code"] == "DRAFT_DELIVERY_TICKET" and s["subjectId"] == other_oid for s in result["suggestions"]
    )
