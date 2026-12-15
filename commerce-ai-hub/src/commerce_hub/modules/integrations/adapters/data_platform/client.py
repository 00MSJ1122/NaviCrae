"""Same ERP transport and credentials; no arbitrary URL, write or fabricated endpoint."""
from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient
from commerce_hub.foundation.errors import HubError


class PerformanceClient(ErpClient):
    max_calls = 120
    max_seconds = 60
    read_resources = frozenset({"store-authorizations", "data-contract", "ad-traffic-facts", "sales-orders"})
    detail_resources = frozenset()

    async def rows(self, resource, store_id, maximum):
        if resource not in {"ad-traffic-facts", "sales-orders"}:
            raise HubError("ERP_ENDPOINT_DENIED", 409)
        rows, total = [], None
        for offset in range(0, maximum + 1, 200):
            data = await self._get("/api/v1/" + resource, {"store_id": store_id, "limit": 200, "offset": offset})
            if (not isinstance(data.get("items"), list) or type(data.get("total")) is not int
                    or data.get("offset") != offset or data.get("limit") != 200
                    or len(data["items"]) > 200 or total is not None and total != data["total"]):
                raise HubError("ERP_PAGE_INCOMPLETE", 409)
            total = data["total"]
            if total > maximum:
                raise HubError("PERFORMANCE_ROW_LIMIT", 409)
            rows.extend(data["items"])
            if len(rows) == total:
                return rows
            if not data["items"] or len(rows) > total:
                raise HubError("ERP_PAGE_INCOMPLETE", 409)
        raise HubError("PERFORMANCE_ROW_LIMIT", 409)
