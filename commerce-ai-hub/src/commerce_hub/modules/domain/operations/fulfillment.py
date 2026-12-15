"""Pure, deterministic order fulfilment and logistics rules (11–12)."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json


def _stamp(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


class _Analysis:
    """Shared private evidence handling; no network, persistence or clock reads."""

    def __init__(self, bundle, asof, stages, fields, dated=None):
        self.cutoff = _stamp(asof)
        if self.cutoff is None:
            raise ValueError("asof must be an ISO datetime with timezone")
        self.stages, self.rows, self.available, self.unknown = stages, {}, {}, set()
        self.unknown_tracking_scopes = set()
        self.unscoped_unknown = set()
        self.raw_counts = {}
        self.result = {key: [] for key in ("findings", "metrics", "gaps", "suggestions", "stages")}
        for resource, required in fields.items():
            source = bundle.get("resources", {}).get(resource, {})
            self.available[resource] = source.get("status") == "AVAILABLE"
            self.rows[resource] = []
            self.raw_counts[resource] = 0
            if not self.available[resource]:
                self.gap(resource, source.get("reason") or "Resource unavailable or missing")
                self.mark_unknown(resource)
                continue
            if source.get("coverage") != "COMPLETE":
                self.gap(resource, "Coverage is not COMPLETE; totals are unknown")
                self.mark_unknown(resource)
            records = source.get("records")
            if not isinstance(records, list):
                self.gap(resource, "records array missing or invalid")
                self.mark_unknown(resource)
                continue
            groups = defaultdict(list)
            for row in records:
                if not isinstance(row, dict) or row.get("id") in (None, ""):
                    self.gap(resource, "Record missing stable id")
                    self.mark_unknown(resource, row)
                    continue
                groups[str(row["id"])].append(row)
            for identity, group in sorted(groups.items()):
                if len({json.dumps(r, sort_keys=True, ensure_ascii=False) for r in group}) > 1:
                    self.finding(
                        "DUPLICATE_ID_CONFLICT",
                        self.stage(resource),
                        resource,
                        group[0],
                        "Conflicting versions excluded; dependent totals are unknown.",
                        severity="HIGH",
                    )
                    self.gap(resource, f"{resource}/{identity} conflicting ID versions")
                    for variant in group:
                        self.mark_unknown(resource, variant)
                    continue
                row = group[0]
                if any(
                    bundle.get(key) is not None and row.get(key) is not None and bundle[key] != row[key]
                    for key in ("tenantId", "storeId", "environment")
                ):
                    self.gap(resource, f"{resource}/{identity} lies outside the bundle scope; excluded")
                    self.mark_unknown(resource, row)
                    continue
                for field in required.split():
                    if row.get(field) in (None, ""):
                        self.gap(resource, f"{self.ref(resource, row)} missing {field}")
                date_field = (dated or {}).get(resource) or ("occurredAt" if "occurredAt" in row else None)
                if date_field:
                    when = self.date(resource, row, date_field)
                    if when is None:
                        self.mark_unknown(resource, row)
                        continue
                    if when > self.cutoff:
                        self.finding(
                            "FUTURE_EVENT",
                            self.stage(resource),
                            resource,
                            row,
                            "Future fact excluded from this as-of analysis.",
                        )
                        self.gap(resource, f"{self.ref(resource, row)} future fact excluded")
                        continue
                self.raw_counts[resource] += len(group)
                self.rows[resource].append(row)

    def mark_unknown(self, resource, row=None):
        self.unknown.add(resource)
        if (
            resource == "trackingEvents"
            and isinstance(row, dict)
            and all(
                row.get(field) is not None and str(row[field]).strip() for field in ("orderId", "packageId")
            )
        ):
            self.unknown_tracking_scopes.add((row["orderId"], row["packageId"]))
        else:
            self.unscoped_unknown.add(resource)

    def stage(self, resource):
        return next(stage for stage, names in self.stages.items() if resource in names)

    @staticmethod
    def ref(resource, row):
        return f"{resource}/{row.get('id', '<missing>')}"

    def gap(self, resource, reason):
        for stage, names in self.stages.items():
            if resource in names:
                self.result["gaps"].append(dict(stage=stage, resource=resource, reason=reason))

    def finding(self, code, stage, resource, row, message, refs=None, severity="MEDIUM"):
        self.result["findings"].append(
            dict(
                code=code,
                stage=stage,
                severity=severity,
                subjectType=resource,
                subjectId=str(row.get("id", "<missing>")),
                sku=row.get("sku"),
                warehouseId=row.get("warehouseId"),
                message=message,
                evidenceRefs=sorted(set(refs or [self.ref(resource, row)])),
            )
        )

    def number(self, resource, row, field):
        try:
            number = Decimal(str(row.get(field)))
            if not number.is_finite() or number < 0:
                raise InvalidOperation
            return number
        except (InvalidOperation, ValueError, TypeError):
            self.gap(resource, f"{self.ref(resource, row)} missing or invalid nonnegative {field}")
            return None

    def date(self, resource, row, field):
        stamp = _stamp(row.get(field))
        if stamp is None:
            self.gap(resource, f"{self.ref(resource, row)} missing or invalid timezone date {field}")
        return stamp

    def total(self, resource, rows, field):
        values = [self.number(resource, r, field) for r in rows]
        return None if resource in self.unknown or None in values else sum(values, Decimal(0))

    def metric(self, code, value, unit="quantity"):
        text = None if value is None else format(Decimal(value), "f")
        if text and "." in text:
            text = text.rstrip("0").rstrip(".")
        self.result["metrics"].append(dict(code=code, value=text, unit=unit))

    def suggest(self, code, stage, subject_id, message):
        self.result["suggestions"].append(
            dict(code=code, stage=stage, subjectId=str(subject_id), message=message)
        )

    def finish(self):
        for stage, names in self.stages.items():
            status = "COMPLETE"
            if not any(self.available[n] for n in names):
                status = "UNAVAILABLE"
            elif any(g["stage"] == stage for g in self.result["gaps"]):
                status = "PARTIAL"
            self.result["stages"].append(dict(code=stage, status=status))
        for key, values in self.result.items():
            unique = {json.dumps(v, sort_keys=True, ensure_ascii=False): v for v in values}
            self.result[key] = [unique[k] for k in sorted(unique)]
        return self.result


def analyze_fulfillment(bundle: dict, asof: str, stall_hours=48) -> dict:
    """Return stages 11 and 12; quantities use actual, SKU-linked outbounds."""
    stages = {
        "11": ("orders", "allocations", "packages", "outbounds"),
        "12": ("orders", "packages", "outbounds", "trackingEvents", "tickets"),
    }
    fields = {
        "orders": "id sku quantity allocatedQty status promisedShipAt promisedDeliveryAt",
        "allocations": "id orderId sku warehouseId quantity",
        "packages": "id orderId sku quantity shippedQty status",
        "outbounds": "id orderId packageId sku warehouseId quantity occurredAt status",
        "trackingEvents": "id orderId packageId occurredAt status",
        "tickets": "id orderId category status occurredAt",
    }
    ctx = _Analysis(
        bundle, asof, stages, fields, {n: "occurredAt" for n in ("outbounds", "trackingEvents", "tickets")}
    )
    rows = ctx.rows
    orders = {str(r["id"]): r for r in rows["orders"]}
    for resource, allowed in {
        "orders": {
            "OPEN",
            "PENDING",
            "PROCESSING",
            "SHIPPED",
            "FULFILLED",
            "DELIVERED",
            "CLOSED",
            "CANCELLED",
            "CANCELED",
        },
        "tickets": {"OPEN", "PENDING", "IN_PROGRESS", "REOPENED", "CLOSED", "RESOLVED", "CANCELLED"},
    }.items():
        for row in rows[resource]:
            if row.get("status") not in allowed:
                ctx.gap(resource, f"{ctx.ref(resource, row)} unrecognized state")
                ctx.mark_unknown(resource, row)
    package_index = {str(r["id"]): r for r in rows["packages"]}
    valid = []
    for resource in ("allocations", "packages", "outbounds"):
        for row in rows[resource]:
            parent = orders.get(str(row.get("orderId")))
            if parent is None or not row.get("sku") or row.get("sku") != parent.get("sku"):
                ctx.finding(
                    "ORPHAN_REFERENCE",
                    "11",
                    resource,
                    row,
                    "Order/SKU cannot be linked to the read order scope.",
                )
                ctx.gap(resource, f"{ctx.ref(resource, row)} order/SKU reference unresolved")
                ctx.unknown.add(resource)
            elif resource == "outbounds" and row.get("status") in ("SHIPPED", "COMPLETED", "SUCCEEDED"):
                package = package_index.get(str(row.get("packageId")))
                if (
                    package is None
                    or package.get("orderId") != row.get("orderId")
                    or package.get("sku") != row.get("sku")
                    or "packages" in ctx.unknown
                ):
                    ctx.finding(
                        "PACKAGE_REFERENCE_CONFLICT",
                        "11",
                        resource,
                        row,
                        "Outbound package is missing, uncertain or belongs to another order/SKU.",
                        [ctx.ref(resource, row)] + ([ctx.ref("packages", package)] if package else []),
                        "HIGH",
                    )
                    ctx.gap(
                        resource,
                        f"{ctx.ref(resource, row)} package reference cannot establish the quantity chain",
                    )
                    ctx.unknown.add(resource)
                else:
                    valid.append(row)
            elif resource == "outbounds" and row.get("status") not in (
                "CANCELLED",
                "FAILED",
                "PENDING",
                "DRAFT",
            ):
                ctx.gap(resource, f"{ctx.ref(resource, row)} unrecognized outbound status")
                ctx.unknown.add(resource)
    ctx.metric("shipped_quantity", ctx.total("outbounds", valid, "quantity"))
    remaining = Decimal(0) if not ({"orders", "outbounds"} & ctx.unknown) else None
    for order in rows["orders"]:
        oid, sku = order["id"], order.get("sku")
        shipments = [r for r in valid if r.get("orderId") == oid and r.get("sku") == sku]
        allocated = [r for r in rows["allocations"] if r.get("orderId") == oid and r.get("sku") == sku]
        packages = [r for r in rows["packages"] if r.get("orderId") == oid and r.get("sku") == sku]
        quantity = ctx.number("orders", order, "quantity")
        stated_allocated = ctx.number("orders", order, "allocatedQty")
        actual_allocated = ctx.total("allocations", allocated, "quantity")
        shipped = ctx.total("outbounds", shipments, "quantity")
        refs = [ctx.ref("orders", order)] + [ctx.ref("outbounds", r) for r in shipments]
        if (
            stated_allocated is not None
            and actual_allocated is not None
            and stated_allocated != actual_allocated
        ):
            ctx.finding(
                "ALLOCATION_QUANTITY_CONFLICT",
                "11",
                "orders",
                order,
                "Order allocated quantity differs from linked allocation rows.",
                refs,
            )
        if quantity is None or shipped is None or not sku:
            remaining = None
        else:
            if remaining is not None:
                remaining += (
                    Decimal(0)
                    if order.get("status") in {"CANCELLED", "CANCELED"}
                    else max(quantity - shipped, Decimal(0))
                )
            if shipped > quantity or (stated_allocated is not None and stated_allocated > quantity):
                ctx.finding(
                    "SHIPMENT_QUANTITY_CONFLICT",
                    "11",
                    "orders",
                    order,
                    "Shipped or allocated quantity exceeds ordered quantity.",
                    refs,
                    "HIGH",
                )
            promise = ctx.date("orders", order, "promisedShipAt")
            if (
                shipped < quantity
                and promise is not None
                and promise < ctx.cutoff
                and order.get("status") in {"OPEN", "PENDING", "PROCESSING", "SHIPPED", "FULFILLED"}
            ):
                ctx.finding(
                    "SHIPMENT_OVERDUE",
                    "11",
                    "orders",
                    order,
                    "Actual outbound quantity is below the order quantity after promised shipment.",
                    refs,
                )
                ctx.suggest(
                    "REVIEW_SUPPLY_ALLOCATION",
                    "11",
                    oid,
                    "Review SKU inventory, supply and allocation evidence before resolving the unshipped balance.",
                )
        for package in packages:
            pkg_qty = ctx.number("packages", package, "quantity")
            stated = ctx.number("packages", package, "shippedQty")
            pkg_out = [r for r in shipments if r.get("packageId") == package["id"]]
            actual = ctx.total("outbounds", pkg_out, "quantity")
            if None not in (pkg_qty, stated, actual) and (
                stated > pkg_qty or actual > pkg_qty or stated != actual
            ):
                ctx.finding(
                    "PACKAGE_QUANTITY_CONFLICT",
                    "11",
                    "packages",
                    package,
                    "Package quantity chain disagrees with actual outbounds.",
                    [ctx.ref("packages", package)] + [ctx.ref("outbounds", r) for r in pkg_out],
                    "HIGH",
                )
        # Logistics clocks are per actually shipped package, never a not-yet-shipped order.
        latest: dict[str, dict] = {}
        unknown_state_at: dict[str, datetime] = {}
        uncertain_packages = {pid for order_id, pid in ctx.unknown_tracking_scopes if order_id == oid}
        shipped_packages = {
            r.get("packageId") for r in shipments if ctx.number("outbounds", r, "quantity") not in (None, 0)
        }
        for event in rows["trackingEvents"]:
            if event.get("orderId") != oid or event.get("packageId") not in shipped_packages:
                continue
            pid = event["packageId"]
            stamp = ctx.date("trackingEvents", event, "occurredAt")
            if event.get("status") not in {
                "IN_TRANSIT",
                "PICKED_UP",
                "OUT_FOR_DELIVERY",
                "EXCEPTION",
                "DELIVERED",
                "DELAYED",
                "SHIPPED",
                "WAREHOUSE_RECEIVED",
                "FBA_RECEIVED",
            }:
                unknown_state_at[pid] = max(unknown_state_at.get(pid, stamp), stamp)
                ctx.gap("trackingEvents", f"{ctx.ref('trackingEvents', event)} unrecognized observed state")
                continue
            previous = latest.get(pid)
            stamp = ctx.date("trackingEvents", event, "occurredAt")
            package_outbounds = [r for r in shipments if r.get("packageId") == pid]
            dispatched_at = max(ctx.date("outbounds", r, "occurredAt") for r in package_outbounds)
            if stamp < dispatched_at:
                uncertain_packages.add(pid)
                ctx.finding(
                    "TRACKING_TIME_CONFLICT",
                    "12",
                    "orders",
                    order,
                    "Parcel tracking predates its outbound quantity chain; current state is uncertain.",
                    [ctx.ref("trackingEvents", event)] + [ctx.ref("outbounds", r) for r in package_outbounds],
                    "HIGH",
                )
                ctx.gap("trackingEvents", f"orders/{oid} package {pid} tracking precedes outbound")
                continue
            if previous is None or (stamp, str(event["id"])) > (
                ctx.date("trackingEvents", previous, "occurredAt"),
                str(previous["id"]),
            ):
                latest[pid] = event
        for pid, stamp in unknown_state_at.items():
            if pid not in latest or stamp >= ctx.date("trackingEvents", latest[pid], "occurredAt"):
                uncertain_packages.add(pid)
        for pid, event in list(latest.items()):
            simultaneous = [
                r
                for r in rows["trackingEvents"]
                if r.get("orderId") == oid
                and r.get("packageId") == pid
                and r.get("occurredAt") is not None
                and ctx.date("trackingEvents", r, "occurredAt")
                == ctx.date("trackingEvents", event, "occurredAt")
            ]
            if len({r.get("status") for r in simultaneous}) > 1:
                uncertain_packages.add(pid)
                ctx.finding(
                    "TRACKING_STATUS_CONFLICT",
                    "12",
                    "orders",
                    order,
                    "Latest parcel events at the same time disagree; delivery state is unknown.",
                    [ctx.ref("trackingEvents", r) for r in simultaneous],
                    "HIGH",
                )
                ctx.gap(
                    "trackingEvents", f"orders/{oid} package {pid} conflicting simultaneous tracking states"
                )
                del latest[pid]
        tracking_unknown = "trackingEvents" in ctx.unscoped_unknown or bool(
            uncertain_packages & shipped_packages
        )
        delivered = (
            quantity is not None
            and shipped is not None
            and shipped >= quantity
            and not tracking_unknown
            and bool(shipped_packages)
            and all(p in latest and latest[p].get("status") == "DELIVERED" for p in shipped_packages)
        )
        chasers = [
            r
            for r in rows["tickets"]
            if r.get("orderId") == oid
            and r.get("category") == "DELIVERY"
            and r.get("status") in ("OPEN", "PENDING", "IN_PROGRESS", "REOPENED")
        ]
        exception = False
        for event in latest.values():
            if "trackingEvents" in ctx.unscoped_unknown or event.get("packageId") in uncertain_packages:
                # Conflicting newer facts cannot prove continuous age of older facts.
                continue
            event_refs = refs + [ctx.ref("trackingEvents", event)]
            status = event.get("status")
            if status == "EXCEPTION":
                exception = True
                ctx.finding(
                    "LOGISTICS_EXCEPTION",
                    "12",
                    "orders",
                    order,
                    "Latest parcel event reports an exception.",
                    event_refs,
                )
            if (
                status != "DELIVERED"
                and (ctx.cutoff - ctx.date("trackingEvents", event, "occurredAt")).total_seconds()
                >= Decimal(str(stall_hours)) * 3600
            ):
                exception = True
                ctx.finding(
                    "LOGISTICS_STALLED",
                    "12",
                    "orders",
                    order,
                    "Latest effective parcel event exceeds the configured stall interval.",
                    event_refs,
                )
        for pid in sorted(shipped_packages - set(latest), key=str):
            ctx.gap("trackingEvents", f"orders/{oid} package {pid} has no effective tracking event")
        delivery_promise = ctx.date("orders", order, "promisedDeliveryAt")
        if delivered and chasers:
            ctx.finding(
                "DELIVERY_STATUS_CONFLICT",
                "12",
                "orders",
                order,
                "Carrier delivery and unresolved customer delivery ticket conflict; review evidence.",
                refs
                + [ctx.ref("trackingEvents", r) for r in latest.values()]
                + [ctx.ref("tickets", r) for r in chasers],
            )
        elif (
            shipped_packages
            and not delivered
            and not tracking_unknown
            and delivery_promise is not None
            and delivery_promise < ctx.cutoff
        ):
            exception = True
            ctx.finding(
                "DELIVERY_OVERDUE",
                "12",
                "orders",
                order,
                "Shipped parcels lack complete delivery evidence after the promised delivery.",
                refs,
            )
        if exception and chasers and not delivered:
            ctx.suggest(
                "DRAFT_DELIVERY_TICKET",
                "12",
                oid,
                "Prepare one internal follow-up draft linked to the existing unresolved delivery ticket and logistics evidence; review before any action.",
            )
    ctx.metric("unshipped_quantity", remaining)
    return ctx.finish()
