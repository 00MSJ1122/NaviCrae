"""Pure aftersales reconciliation and structured VOC analysis (stage 13)."""

from collections import defaultdict
from decimal import Decimal

from .fulfillment import _Analysis


def analyze_service(bundle: dict, asof: str, stall_hours=48) -> dict:
    """Analyze only stage 13. Fulfilment is a separate graph node.

    Suggestions are internal review drafts. No refund, ticket or procurement writes
    and no raw customer text is inspected or returned.
    """
    fields = {
        "orders": "id sku quantity currency",
        "returns": "id orderId sku requestedQty receivedQty authorizedAmount currency status",
        "refunds": "id returnId orderId amount currency status",
        "voices": "id sourceId orderId sku category issue occurredAt status",
        "cohorts": "id sku maturedOrders qualityComplaints matureAt",
    }
    ctx = _Analysis(
        bundle, asof, {"13": tuple(fields)}, fields, {"voices": "occurredAt", "cohorts": "matureAt"}
    )
    rows = ctx.rows
    orders = {str(r["id"]): r for r in rows["orders"]}
    returns = {str(r["id"]): r for r in rows["returns"]}
    return_valid = {}
    for row in rows["returns"]:
        order = orders.get(str(row.get("orderId")))
        linked = order is not None and row.get("sku") and row.get("sku") == order.get("sku")
        return_valid[row["id"]] = bool(linked)
        if not linked:
            ctx.finding(
                "ORPHAN_REFERENCE",
                "13",
                "returns",
                row,
                "Return cannot be linked to an order/SKU in the read store scope.",
            )
            ctx.gap("returns", f"{ctx.ref('returns', row)} unresolved order/SKU reference")
        requested = ctx.number("returns", row, "requestedQty")
        received = ctx.number("returns", row, "receivedQty")
        ctx.number("returns", row, "authorizedAmount")
        if requested is not None and received is not None and received > requested:
            ctx.finding(
                "RETURN_QUANTITY_CONFLICT",
                "13",
                "returns",
                row,
                "Warehouse received quantity exceeds requested return quantity.",
                severity="HIGH",
            )
    for row in rows["returns"]:
        state = row.get("status")
        if state not in {
            "OPEN",
            "REQUESTED",
            "APPROVED",
            "AUTHORIZED",
            "RECEIVED",
            "COMPLETED",
            "CLOSED",
            "CANCELLED",
            "CANCELED",
            "REJECTED",
            "PENDING",
        }:
            ctx.gap("returns", f"{ctx.ref('returns', row)} unknown return state")
        if (
            state == "RECEIVED"
            and ctx.number("returns", row, "requestedQty") not in (None, Decimal(0))
            and ctx.number("returns", row, "receivedQty") == Decimal(0)
        ):
            ctx.finding(
                "RETURN_STATE_CONFLICT",
                "13",
                "returns",
                row,
                "Return states received but observed physical receipt is zero.",
                severity="HIGH",
            )
        if state in {"CANCELLED", "CANCELED", "REJECTED"} and (
            (ctx.number("returns", row, "receivedQty") or Decimal(0)) > 0
            or any(r.get("returnId") == row["id"] and r.get("status") == "SUCCEEDED" for r in rows["refunds"])
        ):
            ctx.finding(
                "RETURN_STATE_CONFLICT",
                "13",
                "returns",
                row,
                "Cancelled or rejected return has actual receipt or successful refund evidence.",
                severity="HIGH",
            )
    for order in rows["orders"]:
        linked_returns = [
            r for r in rows["returns"] if r.get("orderId") == order["id"] and r.get("sku") == order.get("sku")
        ]
        limit = ctx.number("orders", order, "quantity")
        for field in ("requestedQty", "receivedQty"):
            quantities = [
                ctx.number("returns", r, field)
                for r in linked_returns
                if field == "receivedQty" or r.get("status") not in {"CANCELLED", "CANCELED", "REJECTED"}
            ]
            if limit is not None and None not in quantities and sum(quantities, Decimal(0)) > limit:
                ctx.finding(
                    "RETURN_ORDER_QUANTITY_CONFLICT",
                    "13",
                    "orders",
                    order,
                    "Cumulative same-order/SKU returns exceed original order quantity.",
                    [ctx.ref("orders", order)] + [ctx.ref("returns", r) for r in linked_returns],
                    "HIGH",
                )
    received = ctx.total("returns", rows["returns"], "receivedQty")
    if not all(return_valid.values()) or "orders" in ctx.unknown:
        received = None
    ctx.metric("return_received_quantity", received)

    currencies = {r.get("currency") for r in rows["refunds"] + rows["returns"] if r.get("currency")}
    nets = {currency: Decimal(0) for currency in currencies}
    broken = set(currencies) if {"orders", "returns", "refunds"} & ctx.unknown else set()
    successful = {}
    net_by_return: dict[str, Decimal] = defaultdict(Decimal)

    def invalidate(row, reason, code=None):
        if row.get("currency"):
            broken.add(row["currency"])
        else:
            # The unknown currency could contribute to any monetary aggregate.
            broken.update(currencies)
        ctx.gap("refunds", f"{ctx.ref('refunds', row)} {reason}")
        if code:
            ctx.finding(code, "13", "refunds", row, reason, severity="HIGH")

    valid = {}
    for row in rows["refunds"]:
        rid, oid = row.get("returnId"), row.get("orderId")
        returned, order = returns.get(str(rid)), orders.get(str(oid))
        amount = ctx.number("refunds", row, "amount")
        currency = row.get("currency")
        if not returned or not order or returned.get("orderId") != oid or not return_valid.get(rid):
            invalidate(row, "Refund cannot be linked to the read order and return scope.", "ORPHAN_REFERENCE")
            continue
        if currency is None or not returned.get("currency") or not order.get("currency"):
            invalidate(row, "Missing currency makes refund reconciliation unknown.")
            continue
        if currency != returned["currency"] or currency != order["currency"]:
            invalidate(
                row, "Refund, return authorization and order currencies differ.", "REFUND_CURRENCY_CONFLICT"
            )
            broken.add(returned["currency"])
            continue
        if amount is None or ctx.number("returns", returned, "authorizedAmount") is None:
            invalidate(row, "Refund amount or return authorization is unknown.")
            continue
        valid[row["id"]] = (row, amount)
        status = row.get("status")
        if status == "SUCCEEDED":
            successful[row["id"]] = (row, amount)
            nets[currency] += amount
            net_by_return[rid] += amount
        elif status not in ("FAILED", "CANCELLED", "REVERSED"):
            invalidate(row, "Unrecognized refund transaction status.")
    reversed_ids = set()
    for identity in sorted(valid, key=str):
        row, amount = valid[identity]
        if row.get("status") != "REVERSED":
            continue
        original_id = row.get("reversesId")
        original = successful.get(original_id)
        if original_id in reversed_ids:
            ctx.finding(
                "REFUND_REVERSAL_CONFLICT",
                "13",
                "refunds",
                row,
                "Successful transaction has already been reversed; duplicate reversal excluded.",
                severity="HIGH",
            )
            ctx.gap("refunds", f"{ctx.ref('refunds', row)} duplicate reversal excluded")
            continue
        if (
            original is None
            or original[0].get("currency") != row.get("currency")
            or original[0].get("returnId") != row.get("returnId")
            or original[1] != amount
        ):
            invalidate(
                row,
                "Reversal must reference one known matching successful transaction.",
                "REFUND_REVERSAL_CONFLICT",
            )
            continue
        reversed_ids.add(original_id)
        nets[row["currency"]] -= original[1]
        net_by_return[row["returnId"]] -= original[1]
    for row in rows["returns"]:
        authorized = ctx.number("returns", row, "authorizedAmount")
        if (
            authorized is not None
            and row.get("currency") not in broken
            and net_by_return[row["id"]] > authorized
        ):
            ctx.finding(
                "REFUND_AUTHORIZATION_EXCEEDED",
                "13",
                "returns",
                row,
                "Net successful refunds exceed the same-currency return authorization.",
                [ctx.ref("returns", row)]
                + [ctx.ref("refunds", r) for r in rows["refunds"] if r.get("returnId") == row["id"]],
                "HIGH",
            )
    for currency in sorted(currencies):
        ctx.metric(f"refund_net:{currency}", None if currency in broken else nets[currency], currency)

    # First remove imported source duplicates, then collapse cases or safe fallback keys.
    ctx.metric("voc_raw_count", ctx.raw_counts["voices"] if "voices" not in ctx.unknown else None, "count")
    conflicted_quality_skus = set()
    conflict_skus = set()
    for identity_field in ("sourceId", "caseId"):
        groups = defaultdict(list)
        for row in rows["voices"]:
            if row.get(identity_field):
                groups[row[identity_field]].append(row)
        for identity, group in sorted(groups.items(), key=lambda item: str(item[0])):
            meanings = {(r.get("orderId"), r.get("sku"), r.get("category"), r.get("issue")) for r in group}
            if len(meanings) <= 1:
                continue
            ctx.unknown.add("voices")
            ctx.gap(
                "voices",
                f"Conflicting structured classifications share {identity_field}={identity}; counts unknown",
            )
            for row in group:
                ctx.finding(
                    "VOC_IDENTITY_CONFLICT",
                    "13",
                    "voices",
                    row,
                    "Shared complaint identity has conflicting classifications; retain all quality signals for review.",
                    [ctx.ref("voices", r) for r in group],
                    "HIGH",
                )
                if row.get("sku"):
                    conflict_skus.add(row["sku"])
                    if row.get("category") == "QUALITY":
                        conflicted_quality_skus.add(row["sku"])
    source_seen, cases_seen, unique = set(), set(), []
    for row in sorted(rows["voices"], key=lambda r: str(r["id"])):
        source = row.get("sourceId")
        if source and source in source_seen:
            continue
        if source:
            source_seen.add(source)
        category, issue = row.get("category"), row.get("issue")
        if category not in ("QUALITY", "DELIVERY", "RETURN_REFUND", "OTHER") or issue not in (
            "DEFECT",
            "DAMAGED",
            "MISSING_ITEM",
            "LATE",
            "OTHER",
        ):
            ctx.gap("voices", f"{ctx.ref('voices', row)} invalid controlled category/issue")
            ctx.unknown.add("voices")
            continue
        fallback = (row.get("orderId"), row.get("sku"), category, issue)
        key = ("case", row["caseId"]) if row.get("caseId") else ("fallback", *fallback)
        if not row.get("caseId") and None in fallback:
            ctx.gap("voices", f"{ctx.ref('voices', row)} lacks a complete deduplication key")
            ctx.unknown.add("voices")
            continue
        if key in cases_seen:
            continue
        cases_seen.add(key)
        unique.append(row)
    ctx.metric("voc_deduplicated_count", len(unique) if "voices" not in ctx.unknown else None, "count")
    for category in ("QUALITY", "DELIVERY", "RETURN_REFUND", "OTHER"):
        ctx.metric(
            f"voc_category:{category}",
            sum(r.get("category") == category for r in unique) if "voices" not in ctx.unknown else None,
            "count",
        )
    skus = {r.get("sku") for r in unique + rows["cohorts"] if r.get("sku")} | conflict_skus
    for sku in sorted(skus):
        complaints = [r for r in unique if r.get("sku") == sku and r.get("category") == "QUALITY"]
        cohorts = [r for r in rows["cohorts"] if r.get("sku") == sku]
        numerator = ctx.total("cohorts", cohorts, "qualityComplaints") if cohorts else None
        denominator = ctx.total("cohorts", cohorts, "maturedOrders") if cohorts else None
        if numerator is None:
            numerator = None if "voices" in ctx.unknown else Decimal(len(complaints))
        rate = None
        if denominator is not None and denominator > 0 and "cohorts" not in ctx.unknown and cohorts:
            cohort_numerator = ctx.total("cohorts", cohorts, "qualityComplaints")
            if cohort_numerator is not None and cohort_numerator <= denominator:
                rate = cohort_numerator / denominator
            elif cohort_numerator is not None:
                ctx.gap("cohorts", f"SKU {sku} quality complaints exceed matured orders")
        else:
            ctx.gap("cohorts", f"SKU {sku} lacks a known positive matured-order denominator")
        ctx.metric(f"quality_complaints:{sku}", numerator, "count")
        ctx.metric(f"quality_complaint_rate:{sku}", rate, "ratio")
        for metric in ctx.result["metrics"][-2:]:
            metric["sku"] = sku
            if len(cohorts) == 1 and cohorts[0].get("periodFrom") and cohorts[0].get("periodTo"):
                metric["window"] = {"from": cohorts[0]["periodFrom"], "to": cohorts[0]["periodTo"]}
                metric["sourceBasis"] = "MATURE_COHORT"
            else:
                metric["sourceBasis"] = "OBSERVED_VOC" if not cohorts else "COHORT_PERIOD_UNKNOWN"
        if complaints or sku in conflicted_quality_skus or (numerator is not None and numerator > 0):
            ctx.suggest(
                "REVIEW_REPLENISHMENT_QUALITY",
                "13",
                sku,
                "Review structured quality signals and mature-cohort evidence in replenishment risk analysis before changing any procurement plan.",
            )
    # Missing case/order identity prevents a rate or deduplicated count, but does not erase an observed quality classification.
    for observed in rows["voices"]:
        if observed.get("category") == "QUALITY" and observed.get("sku"):
            ctx.suggest(
                "REVIEW_REPLENISHMENT_QUALITY",
                "13",
                observed["sku"],
                "Review structured quality signals and mature-cohort evidence in replenishment risk analysis before changing any procurement plan.",
            )
    for item in ctx.result["findings"]:
        ctx.suggest(
            "REVIEW_" + item["code"],
            "13",
            item["subjectId"],
            "Review the cited structured evidence and prepare an internal reconciliation draft.",
        )
    return ctx.finish()
