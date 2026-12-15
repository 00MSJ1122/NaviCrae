"""One lossless formatting policy at ERP read boundaries; never invent business facts."""

import copy
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VERSION = "erp-normalization-v1"
MAX_NUMBER = Decimal("1e12")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_GROUPED = re.compile(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?\Z")
_DATE = re.compile(r"[0-9]{4}[-/][0-9]{2}[-/][0-9]{2}\Z")
_TIME = re.compile(r"[0-9]{4}[-/][0-9]{2}[-/][0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:[zZ]|[+-][0-9]{2}:?[0-9]{2})?\Z")


def text(value):
    if not isinstance(value, str):
        return None
    return value.strip() or None


def identifier(value):
    """Business keys stay case sensitive, including every leading zero."""
    return str(value) if type(value) is int else text(value)


def source_id(value):
    """Only canonical integer database keys can join an integer ERP identity."""
    value = identifier(value)
    if value is not None and re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        return int(value)
    return value


def decimal_value(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    raw = str(value).strip()
    if len(raw) > 100 or not raw:
        return None
    if _GROUPED.fullmatch(raw):
        raw = raw.replace(",", "")
    if not _NUMBER.fullmatch(raw):
        return None
    try:
        number = Decimal(raw)
        if not number.is_finite() or number < 0 or number > MAX_NUMBER or number.as_tuple().exponent < -18:
            return None
        return number
    except (InvalidOperation, ValueError):
        return None


def number(value):
    parsed = decimal_value(value)
    if parsed is None:
        return None
    if parsed == 0:
        return "0"
    wire = format(parsed, "f")
    return wire.rstrip("0").rstrip(".") if "." in wire else wire


def integer(value):
    parsed = decimal_value(value)
    return int(parsed) if parsed is not None and parsed == parsed.to_integral_value() else None


def currency(value):
    value = text(value)
    if value is None:
        return None
    value = value.upper()
    value = {"RMB": "CNY"}.get(value, value)
    return value if re.fullmatch(r"[A-Z]{3}", value) else None


def unit(value):
    value = text(value)
    if value is None:
        return None
    return {
        "件": "piece", "个": "piece", "pc": "piece", "pcs": "piece", "piece": "piece", "pieces": "piece",
        "箱": "carton", "carton": "carton", "cartons": "carton",
        "套": "set", "set": "set", "sets": "set",
    }.get(value.casefold(), value)


def business_date(value):
    value = text(value)
    if value is None or not _DATE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value.replace("/", "-")).isoformat()
    except ValueError:
        return None


def _datetime(value):
    if isinstance(value, datetime):
        return value
    value = text(value)
    if value is None or not _TIME.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value.replace("/", "-").replace("z", "+00:00").replace("Z", "+00:00"))
    except ValueError:
        return None


def timestamp(value, source_timezone=""):
    parsed = _datetime(value)
    if parsed is None:
        return None
    try:
        if parsed.tzinfo is None:
            if not source_timezone:
                return None
            parsed = parsed.replace(tzinfo=ZoneInfo(source_timezone))
            if parsed.replace(fold=0).utcoffset() != parsed.replace(fold=1).utcoffset():
                return None
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        return None


def source_datetime(value):
    """Retain unknown zone until the business/warehouse profile supplies it."""
    day = business_date(value)
    if day:
        return day
    parsed = _datetime(value)
    if parsed is None:
        return None
    return timestamp(parsed) if parsed.tzinfo is not None else parsed.isoformat()


def fulfillment(value):
    value = text(value)
    if value is None:
        return None
    return {
        "已发货": "fulfilled", "shipped": "fulfilled", "fulfilled": "fulfilled",
        "待发货": "unfulfilled", "未发货": "unfulfilled", "unshipped": "unfulfilled", "unfulfilled": "unfulfilled",
        "partiallyshipped": "partial", "partially_shipped": "partial", "partially_fulfilled": "partial",
        "partial": "partial", "部分发货": "partial",
        "已取消": "cancelled", "已作废": "cancelled", "cancelled": "cancelled", "canceled": "cancelled",
    }.get(value.casefold(), "unknown")


def document_state(value):
    value = text(value)
    return value.casefold() if value else None


def source_status(resource, value):
    value = text(value)
    if value is None:
        return None
    aliases = {
        "purchase-orders": {"pending_order": "待下单", "pending_arrival": "待到货", "completed": "已完成",
                            "received": "已收货", "cancelled": "已取消", "canceled": "已取消", "void": "已作废"},
        "sales-orders": {"shipped": "已发货", "unshipped": "待发货", "cancelled": "已取消", "canceled": "已取消", "void": "已作废"},
        "inbound-orders": {"received": "已入库"},
        "outbound-orders": {"shipped": "已出库"},
    }
    return aliases.get(resource, {}).get(value.casefold(), value)


_NUMBERS = set("allocated_qty matured_orders quality_complaints quantity available defective unavailable_other pending_qty received_qty available_qty defective_qty inspected_qty shipped_qty good_qty bad_qty in_transit_quantity age_days cost daily_sales suggested_qty total_qty amount unit_price moq default_carton_qty".split())
_INTEGERS = set("procurement_lead_days lead_days safety_days".split())
_IDS = set("id record_id tenant_id store_id wid order_id source_id finance_id product_id outbound_id".split())
_TEXT = set("sku name style color size category supplier_name warehouse_name shipping_warehouse destination_name destination store_name platform site order_sn purchase_order_sn platform_order_sn batch_no recommendation_no plan_no shipment_id status_text approval_status qc_status state status payment_status refund_status source_resource".split())
_TIMES = set("promised_ship_at promised_delivery_at actual_received_at actual_shipped_at previous_eta occurred_at allocated_at period_from period_to mature_at as_of order_time created_at updated_at created_time create_time planned_arrival expected_arrival_date eta shipped_at received_at refunded_at authorized_at entry_time".split())
_DATES = {"stockout_date", "suggested_purchase_date"}


class NormalizationAudit:
    def __init__(self):
        self.groups = {}
        self.samples = {}

    def observe(self, resource, row_id, field, before, after, context=None):
        if after is not None and type(before) is type(after) and before == after:
            return
        context = context or {}
        key = (resource, tuple(context.items()))
        counts = self.groups.setdefault(key, {"converted": 0, "missing": 0, "invalid": 0})
        if after is not None:
            counts["converted"] += 1
            return
        missing = before is None or isinstance(before, str) and not before.strip()
        counts["missing" if missing else "invalid"] += 1
        partition = (resource, *(context.get(k) for k in ("tenant_id", "store_id", "store_name")))
        if partition not in self.samples and len(self.samples) < 256:
            self.samples[partition] = []
        bucket = self.samples.get(partition)
        if bucket is not None and not missing and len(bucket) >= 200:
            # Preserve malformed values before optional blanks, separately per store/resource.
            victim = next((i for i, (_, issue) in enumerate(bucket) if issue["state"] == "MISSING"), None)
            if victim is not None:
                bucket.pop(victim)
        if bucket is not None and len(bucket) < 200:
            # Only explicitly mapped business fields enter this audit, never whole ERP rows.
            raw = before if before is None or type(before) in (str, int, bool) else (
                str(before) if isinstance(before, (float, Decimal)) else "[" + type(before).__name__ + "]"
            )
            bucket.append((key, {"resource": resource, "sourceId": str(row_id)[:256] if row_id is not None else None,
                                 "field": field, "state": "MISSING" if missing else "INVALID",
                                 "sourceValue": raw[:256] if isinstance(raw, str) else raw}))

    def report(self, include=None):
        accepted = {key for key in self.groups if include is None or include(key[0], dict(key[1]))}
        counts = {name: sum(self.groups[key][name] for key in accepted) for name in ("converted", "missing", "invalid")}
        issues = [value for bucket in self.samples.values() for key, value in bucket if key in accepted]
        issues = sorted(issues, key=lambda item: item["state"] != "INVALID")[:200]
        return {"version": VERSION, **counts, "issues": copy.deepcopy(issues),
                "truncated": counts["missing"] + counts["invalid"] > len(issues)}


def normalize_row(resource, row, audit=None, path="", row_id=None, context=None):
    result = copy.deepcopy(row)
    row_id = row.get("id", row.get("record_id", row_id))
    if context is None:
        context = {k: (source_id(row[k]) if k in _IDS else identifier(row[k]))
                   for k in ("id", "tenant_id", "store_id", "store_name", "platform", "site", "sku") if k in row}
    for key, value in row.items():
        convert = None
        if key in _IDS:
            convert = source_id
        elif key in _NUMBERS:
            convert = number
        elif key in _INTEGERS:
            convert = integer
        elif key in {"currency", "cost_currency"}:
            convert = currency
        elif key == "unit":
            convert = unit
        elif key == "fulfillment_status":
            convert = fulfillment
        elif key == "status_text":
            def convert(item):
                return source_status(resource, item)
        elif key in {"state", "status"}:
            convert = document_state
        elif key in _TEXT:
            convert = identifier if key in {"sku", "style", "order_sn", "purchase_order_sn", "platform_order_sn", "batch_no", "recommendation_no", "plan_no", "shipment_id"} else text
        elif key in _TIMES:
            convert = source_datetime
        elif key in _DATES:
            convert = business_date
        if convert:
            result[key] = convert(value)
            if audit:
                audit.observe(resource, row_id, path + key, value,
                              None if key == "fulfillment_status" and result[key] == "unknown" else result[key], context)
        elif key in {"item_list", "quality_list", "shipments"}:
            if isinstance(value, list):
                result[key] = []
                for i, item in enumerate(value):
                    location = f"{path}{key}[{i}]"
                    if isinstance(item, dict):
                        result[key].append(normalize_row(resource, item, audit, location + ".", row_id, context))
                    else:
                        result[key].append({})
                        if audit:
                            audit.observe(resource, row_id, location, item, None, context)
            else:
                result[key] = None
                if audit:
                    audit.observe(resource, row_id, path + key, value, None, context)
        elif key in {"refund_view", "authorized", "actual"}:
            result[key] = normalize_row(resource, value, audit, path + key + ".", row_id, context) if isinstance(value, dict) else None
            if audit and not isinstance(value, dict):
                audit.observe(resource, row_id, path + key, value, None, context)
    return result


def normalize_rows(resource, rows):
    return [normalize_row(resource, row) for row in rows]


def normalize_response(resource, data, audit=None):
    if not isinstance(data, dict):
        return data
    if "items" in data and isinstance(data["items"], list):
        return {**data, "items": [normalize_row(resource, row, audit) if isinstance(row, dict) else row
                                  for row in data["items"]]}
    return normalize_row(resource, data, audit)
