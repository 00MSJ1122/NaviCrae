"""Reuse verified business pages across all explicitly configured replenishment SKUs."""

from .erp_client import ErpClient
from commerce_hub.foundation.replenishment_errors import ErpError


class BatchErpClient(ErpClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._read_cache = {}
        self.calls = 0

    async def _request(self, method, path, **kwargs):
        self.calls += 1
        return await super()._request(method, path, **kwargs)

    async def get_all(self, path, params=None):
        # These lists can be fetched once for an explicitly authorized SKU set.
        query = dict(params or {})
        if path in {"/api/v1/products", "/api/v1/replenishment", "/api/v1/stock/balances"}:
            query.pop("sku", None)
        rows, partial = await self._get_all_capped(path, query, 120)
        if partial:
            raise ErpError("ERP_PAGE_INCOMPLETE", "ERP 分页未完整读取，不能生成完整补货快照", 409)
        return rows

    async def _get_all_capped(self, path, params, max_pages):
        key = (path, tuple(sorted(params.items())), max_pages)
        if key in self._read_cache:
            return self._read_cache[key]
        rows, total, seen = [], None, set()
        limit = self.settings.ERP_PAGE_LIMIT
        for page in range(max_pages):
            offset = page * limit
            data = await self.get(path, {**params, "limit": limit, "offset": offset})
            items = data.get("items")
            if (
                not isinstance(items, list)
                or type(data.get("total")) is not int
                or data["total"] < 0
                or len(items) > limit
                or data.get("offset", offset) != offset
                or data.get("limit", limit) != limit
                or not all(isinstance(r, dict) and r.get("id") is not None for r in items)
            ):
                raise ErpError("ERP_ENVELOPE_INVALID", "ERP 分页结构不合法", 409)
            if total is not None and total != data["total"]:
                self._read_cache[key] = (rows, True)
                return rows, True
            total = data["total"]
            if any(r["id"] in seen for r in items) or len({r["id"] for r in items}) != len(items):
                self._read_cache[key] = (rows, True)
                return rows, True
            seen.update(r["id"] for r in items)
            rows.extend(items)
            if len(rows) == total:
                self._read_cache[key] = (rows, False)
                return rows, False
            if not items or len(items) < limit or len(rows) > total:
                self._read_cache[key] = (rows, True)
                return rows, True
        self._read_cache[key] = (rows, True)
        return rows, True
