"""Mature, comparable quality cohorts and advisory supply feedback only."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation

from .fulfillment import _stamp


def _empty():
    return {key: [] for key in ("findings", "metrics", "gaps", "suggestions", "stages")}


def _cohorts(bundle, asof):
    cutoff = _stamp(asof)
    if cutoff is None:
        raise ValueError("asof must include a timezone")
    group = bundle.get("resources", {}).get("cohorts", {})
    valid, errors, broken = defaultdict(list), [], set()
    if group.get("status") != "AVAILABLE" or group.get("coverage") != "COMPLETE":
        return {}, ["Complete mature-cohort coverage is unavailable"]
    identities = defaultdict(list)
    for row in group.get("records", []):
        sku = row.get("sku")
        try:
            if not all(isinstance(row.get(k), str) and row[k].strip() for k in ("id", "sku", "definitionId")):
                raise ValueError()
            if any(
                bundle.get(k) is not None and row.get(k) is not None and bundle[k] != row[k]
                for k in ("tenantId", "storeId", "environment")
            ):
                raise ValueError()
            start, end, mature = (_stamp(row.get(k)) for k in ("periodFrom", "periodTo", "matureAt"))
            if start is None or end is None or mature is None or not start < end <= mature <= cutoff:
                raise ValueError()
            n, d = (Decimal(str(row.get(k))) for k in ("qualityComplaints", "maturedOrders"))
            if not n.is_finite() or not d.is_finite() or not 0 <= n <= d or d <= 0:
                raise ValueError()
            identities[row["id"]].append((sku, row["definitionId"], start, end, n, d))
            valid[sku].append((row, start, end, n, d))
        except (ValueError, InvalidOperation, TypeError):
            errors.append(
                f"cohorts/{row.get('id', '<missing>')} has unknown, invalid or unmatured period evidence"
            )
            broken.add(sku)
    for identity, meanings in identities.items():
        if len(set(meanings)) > 1:
            errors.append(f"cohorts/{identity} has conflicting identity versions")
            broken.update(item[0] for item in meanings)
    cleaned = {}
    for sku, points in valid.items():
        periods = defaultdict(list)
        for point in points:
            periods[(point[1], point[2])].append(point)
        unique = []
        for period, variants in periods.items():
            if len({(p[0]["definitionId"], p[3], p[4]) for p in variants}) > 1:
                errors.append(f"SKU {sku} has conflicting duplicate period evidence")
                broken.add(sku)
            unique.append(sorted(variants, key=lambda p: p[0]["id"])[0])
        ordered = sorted(unique, key=lambda p: (p[2], p[1]))
        if any(a[2] > b[1] for a, b in zip(ordered, ordered[1:])):
            errors.append(f"SKU {sku} cohort periods overlap")
            broken.add(sku)
        if len({(p[0]["definitionId"], p[2] - p[1]) for p in ordered}) > 1:
            errors.append(f"SKU {sku} cohort definitions or period durations differ")
            broken.add(sku)
        if sku not in broken and None not in broken:
            cleaned[sku] = ordered
    return cleaned, errors


def current_cohorts(bundle, asof):
    """Return one validated latest point per SKU, never sum historical periods."""
    cohorts, _ = _cohorts(bundle, asof)
    return [cohorts[sku][-1][0] for sku in sorted(cohorts)]


def _finding(stage, code, row, refs, message):
    return dict(
        code=code,
        stage=stage,
        severity="MEDIUM",
        subjectType="quality",
        subjectId=str(row["sku"]),
        sku=row["sku"],
        warehouseId=None,
        message=message,
        evidenceRefs=sorted(set(refs)),
    )


def _suggest(stage, sku):
    return dict(
        code="REVIEW_REPLENISHMENT_QUALITY",
        stage=stage,
        subjectId=sku,
        message="Review cited quality evidence with the supply owner before changing a procurement plan; this is an internal review suggestion.",
    )


def analyze_quality_trends(bundle, asof):
    """Only compare equally defined, mature, nonoverlapping quality periods."""
    result = _empty()
    cohorts, errors = _cohorts(bundle, asof)
    if not cohorts and not errors:
        errors.append("No mature quality cohorts are available")
    for sku, points in sorted(cohorts.items()):
        if len(points) < 2:
            errors.append(f"SKU {sku} lacks two comparable mature quality periods")
            continue
        previous, latest = points[-2:]
        a, b = previous[3] / previous[4], latest[3] / latest[4]
        for code, value, period in (
            ("quality_rate_previous", a, previous),
            ("quality_rate_latest", b, latest),
            ("quality_rate_change", b - a, latest),
        ):
            result["metrics"].append(
                dict(
                    code=f"{code}:{sku}",
                    value=format(value, "f"),
                    unit="ratio",
                    sourceBasis="MATURE_COHORT",
                    window={"from": period[0]["periodFrom"], "to": period[0]["periodTo"]},
                )
            )
        if b > a:
            refs = [f"cohorts/{p[0]['id']}" for p in (previous, latest)]
            result["findings"].append(
                _finding(
                    "13",
                    "QUALITY_TREND_UP",
                    latest[0],
                    refs,
                    "The latest comparable mature quality-complaint rate increased; review product quality evidence.",
                )
            )
            result["suggestions"].append(_suggest("13", sku))
    result["gaps"] = [dict(stage="13", resource="cohorts", reason=reason) for reason in errors]
    result["stages"] = [dict(code="13", status="PARTIAL" if errors else "COMPLETE")]
    return result


def supply_quality_signals(bundle, asof):
    """Retain observed quality risks, without counts, rates or purchase actions."""
    cutoff = _stamp(asof)
    if cutoff is None:
        raise ValueError("asof must include a timezone")
    result, signals = _empty(), defaultdict(list)
    group = bundle.get("resources", {}).get("voices", {})
    if group.get("status") == "AVAILABLE":
        for row in group.get("records", []):
            when = _stamp(row.get("occurredAt"))
            scoped = all(
                bundle.get(k) is None or row.get(k) is None or bundle[k] == row[k]
                for k in ("tenantId", "storeId", "environment")
            )
            if (
                scoped
                and row.get("id")
                and isinstance(row.get("sku"), str)
                and row["sku"].strip()
                and row.get("category") == "QUALITY"
                and when is not None
                and when <= cutoff
            ):
                signals[row["sku"]].append(f"voices/{row['id']}")
    for row in current_cohorts(bundle, asof):
        if Decimal(str(row["qualityComplaints"])) > 0:
            signals[row["sku"]].append(f"cohorts/{row['id']}")
    for sku, refs in sorted(signals.items()):
        result["findings"].append(
            _finding(
                "09",
                "VOC_QUALITY_REVIEW_REQUIRED",
                {"sku": sku},
                refs,
                "Observed aftersales quality evidence requires a supply-quality review; no procurement adjustment is authorized.",
            )
        )
        result["suggestions"].append(_suggest("09", sku))
    return result
