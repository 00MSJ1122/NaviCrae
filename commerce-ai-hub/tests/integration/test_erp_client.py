import asyncio
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings, ROOT
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient


def erp_settings(**kw):
    return Settings(
        erp_username="synthetic",
        erp_password="test-only",
        erp_ca_file=str(ROOT / "assets/erp/observed-public-cert.pem"),
        **kw,
    )


def test_envelopes_refresh_once_and_no_business_writes():
    seen = []

    def send(req):
        seen.append((req.method, req.url.path))
        if req.url.path.endswith("access-token") or req.url.path.endswith("refresh"):
            return httpx.Response(
                200, json={"code": 0, "data": {"access_token": "a" + str(len(seen)), "refresh_token": "r"}}
            )
        if req.url.path.endswith("/me"):
            return httpx.Response(
                401 if len(seen) == 2 else 200, json={"code": 0, "data": {"id": 7, "scope": None}}
            )
        if req.url.path.endswith("sales-orders/1"):
            return httpx.Response(200, json={"id": 1})
        return httpx.Response(200, json={"items": [], "total": 0, "limit": 100, "offset": 0})

    async def run():
        async with ErpClient(erp_settings(), transport=httpx.MockTransport(send)) as c:
            assert (await c.me())["id"] == 7
            assert (await c.detail("sales-orders", 1))["id"] == 1
            assert await c.page("products", {"field": "sku", "q": "SKU1", "match": "exact"}) == []
            with pytest.raises(HubError, match="ERP_ENDPOINT_DENIED"):
                await c.detail("customer-tickets", 1)
            with pytest.raises(HubError, match="ERP_QUERY_DENIED"):
                await c.page("products", {"view": "report"})

    asyncio.run(run())
    assert len([x for x in seen if x[1].endswith("refresh")]) == 1
    assert all(m == "GET" or p.endswith(("access-token", "refresh")) for m, p in seen)
    assert all(p.startswith("/lingxing-erp/") for _, p in seen)


def test_wrong_ca_and_budget_fail_before_send(tmp_path):
    bad = tmp_path / "bad.pem"
    bad.write_text("not a certificate")
    with pytest.raises(HubError, match="ERP_TLS_TRUST_NOT_CONFIRMED"):
        ErpClient(erp_settings().model_copy(update={"erp_ca_file": str(bad)}))
    calls = []

    def send(req):
        calls.append(req)
        return httpx.Response(403, json={})

    async def run():
        async with ErpClient(erp_settings(), transport=httpx.MockTransport(send)) as c:
            c.access_token = "existing"
            with pytest.raises(HubError, match="ERP_SOURCE_DENIED"):
                await c.me()
            assert len(calls) == 1
            c.calls = 20
            with pytest.raises(HubError, match="ERP_BATCH_LIMIT"):
                await c.me()
            assert len(calls) == 1

    asyncio.run(run())
