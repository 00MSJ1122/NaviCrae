"""Checked, bounded enumeration shared by Agent business readers."""

import time
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.erp_normalization import normalize_rows


async def read_pages(client, resource, query, max_pages=120, transform=None):
    rows, total, seen = [], None, {}
    identity_field = "record_id" if resource == "stock/transfers" else "id"
    for page in range(max_pages):
        offset = page * 100
        if (
            getattr(client, "calls", 0) >= client.max_calls - 10
            or time.monotonic() - getattr(client, "started", time.monotonic()) >= client.max_seconds - 20
        ):
            return rows, False, "ERP_FINAL_AUTH_BUDGET_RESERVED"
        try:
            data = await client._get("/api/v1/" + resource, {**query, "limit": 100, "offset": offset})
        except HubError as error:
            return rows, False, error.code
        items = data.get("items")
        if (
            not isinstance(items, list)
            or type(data.get("total")) is not int
            or data["total"] < 0
            or len(items) > 100
            or data.get("offset", offset) != offset
            or data.get("limit", 100) != 100
            or not all(isinstance(row, dict) for row in items)
        ):
            return rows, False, "ERP_ENVELOPE_INVALID"
        if total is not None and total != data["total"]:
            return rows, False, "SOURCE_TOTAL_CHANGED"
        total = data["total"]
        for raw in items:
            raw = normalize_rows(resource, [raw])[0]
            identity = raw.get(identity_field)
            if identity is None:
                return rows, False, "SOURCE_STABLE_ID_MISSING"
            row = transform(raw) if transform else raw
            meaning = digest(row)
            if identity in seen:
                return (
                    rows,
                    False,
                    "SOURCE_ID_CONFLICT" if seen[identity] != meaning else "SOURCE_PAGE_DUPLICATE",
                )
            seen[identity] = meaning
            rows.append(row)
        if len(rows) == total:
            return rows, True, None
        if not items or offset + len(items) > total:
            return rows, False, "SOURCE_PAGE_INCOMPLETE"
        if len(items) < 100:
            return rows, False, "SOURCE_SHORT_PAGE"
    return rows, False, "SOURCE_PAGE_LIMIT"
