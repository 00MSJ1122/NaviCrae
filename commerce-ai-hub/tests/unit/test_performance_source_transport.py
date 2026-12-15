import asyncio
import pytest
from commerce_hub.modules.integrations.adapters.data_platform.client import PerformanceClient
from commerce_hub.foundation.errors import HubError

class Source(PerformanceClient):
    def __init__(self, pages):
        self.pages, self.requests = pages, []
    async def _get(self, path, params):
        self.requests.append((path, params))
        return self.pages.pop(0)

def test_all_pages_are_bounded_and_store_filter_is_upstream():
    rows = [{"id": n} for n in range(201)]
    source = Source([{"items": rows[:200], "total": 201, "offset": 0, "limit": 200},
                     {"items": rows[200:], "total": 201, "offset": 200, "limit": 200}])
    assert asyncio.run(source.rows("ad-traffic-facts", 5, 20000)) == rows
    assert all(p[1]["store_id"] == 5 for p in source.requests)

@pytest.mark.parametrize("page,code", [({"items": [], "total": 1, "offset": 0, "limit": 200}, "ERP_PAGE_INCOMPLETE"),
    ({"items": [], "total": 20001, "offset": 0, "limit": 200}, "PERFORMANCE_ROW_LIMIT")])
def test_incomplete_or_excessive_page_is_never_complete(page, code):
    with pytest.raises(HubError, match=code):
        asyncio.run(Source([page]).rows("ad-traffic-facts", 5, 20000))

def test_transport_has_no_business_write_or_unapproved_resource():
    source = Source([])
    with pytest.raises(HubError, match="ERP_ENDPOINT_DENIED"):
        asyncio.run(source.rows("finance", 5, 100))
    source.started, source.calls = 0, 0
    with pytest.raises(HubError, match="ERP_ENDPOINT_DENIED"):
        asyncio.run(source._send("POST", "/api/v1/ad-traffic-facts", body={}))


@pytest.mark.parametrize("owner", [None, {}, {"actorId": "a"}, {"actorId": "a", "tenantId": "t", "environment": "e", "scopeHash": "h", "extra": "x"}])
def test_malformed_capture_owner_fails_closed(owner):
    from commerce_hub.modules.integrations.performance_sources import validate_owner
    with pytest.raises(HubError, match="PERFORMANCE_CAPTURE_DENIED"):
        validate_owner({"owner": owner, "query": {"storeId": "s"}}, {})
