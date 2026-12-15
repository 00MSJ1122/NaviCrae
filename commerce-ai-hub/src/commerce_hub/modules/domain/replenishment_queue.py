"""Deterministic replenishment candidates from all authorized inventory rows."""

from decimal import Decimal, InvalidOperation

APPROVAL_LABELS = {
    "NOT_SUBMITTED": "待提交审批",
    "PENDING_APPROVAL": "待审批",
    "APPROVED": "已审批",
    "EXECUTING": "提交中",
    "EXECUTED": "已提交 ERP",
    "REJECTED": "未通过",
}


def positive(value):
    try:
        n = Decimal(str(value))
        return n.is_finite() and n > 0
    except (InvalidOperation, ValueError, TypeError):
        return False


def replenishment_candidates(rows):
    # Age or a quality warning alone does not mean that stock should be purchased.
    return [
        row
        for row in rows
        if row.get("warehouseId")
        and (
            positive(row["metrics"]["netGap"]["value"])
            or positive(row["metrics"]["replenishmentQty"]["value"])
        )
    ]


def candidate_reason(row):
    risks = set(row.get("riskCodes", []))
    notes = []
    if "STOCKOUT" in risks:
        notes.append("当前可售库存不足")
    elif "STOCKOUT_BEFORE_LEAD" in risks:
        notes.append("库存预计无法覆盖采购交期")
    else:
        notes.append("库存低于交期与安全库存需求")
    if "QUALITY_BLOCKED" in risks:
        notes.append("须先解除质量限制")
    if "LATE_ARRIVAL" in risks:
        notes.append("已有到货晚于预计售罄日")
    return "；".join(notes)


def queue_page(items, page, size, state="ALL"):
    if state != "ALL":
        items = [r for r in items if r["approvalState"] == state]
    items = sorted(
        items,
        key=lambda r: (
            0 if r["approvalState"] == "PENDING_APPROVAL" else 1,
            0 if r["riskLevel"] == "DANGER" else 1,
            r["metrics"]["suggestedOrderDate"]["value"] or "9999-12-31",
            r["id"],
        ),
    )
    pages = max(1, (len(items) + size - 1) // size)
    page = min(page, pages)
    return items[(page - 1) * size : page * size], {
        "page": page,
        "pageSize": size,
        "totalRows": len(items),
        "hasMore": page < pages,
    }
