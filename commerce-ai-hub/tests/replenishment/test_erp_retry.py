"""T6b 补强：429/5xx/超时 只重试一次，其余错误不重试。"""

from __future__ import annotations

import httpx
import pytest

from commerce_hub.foundation.replenishment_errors import ErpError
from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
from commerce_hub.bootstrap.replenishment_settings import Settings

TOKEN_PAYLOAD = {"data": {"access_token": "tk-1", "expires_in": 7200}}


def _settings() -> Settings:
    return Settings(
        APP_ENV="test",
        ERP_BASE_URL="https://erp.test/lingxing-erp",
        ERP_APP_ID="id",
        ERP_APP_SECRET="secret",
        ERP_TLS_VERIFY=True,
    )


def _client(handler) -> ErpClient:
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, base_url="https://erp.test")
    return ErpClient(_settings(), http=http)


def _auth_then(counter: dict, statuses: list[int]):
    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth" in request.url.path:
            return httpx.Response(200, json=TOKEN_PAYLOAD)
        index = counter["n"]
        counter["n"] += 1
        status = statuses[min(index, len(statuses) - 1)]
        if status >= 400:
            return httpx.Response(status, json={"message": f"status {status}"})
        return httpx.Response(200, json={"items": [], "total": 0})

    return handler


async def test_retries_once_on_503():
    counter = {"n": 0}
    client = _client(_auth_then(counter, [503, 200]))
    data = await client.get("/api/v1/products")
    assert data == {"items": [], "total": 0}
    assert counter["n"] == 2


async def test_retries_once_on_429():
    counter = {"n": 0}
    client = _client(_auth_then(counter, [429, 200]))
    assert await client.get("/api/v1/products") == {"items": [], "total": 0}
    assert counter["n"] == 2


async def test_gives_up_after_single_retry():
    counter = {"n": 0}
    client = _client(_auth_then(counter, [503, 503, 200]))
    with pytest.raises(ErpError) as exc:
        await client.get("/api/v1/products")
    assert exc.value.code == "ERP_BUSY"
    assert counter["n"] == 2  # 原始 1 次 + 重试 1 次，绝不无限试


async def test_does_not_retry_400():
    counter = {"n": 0}
    client = _client(_auth_then(counter, [400]))
    with pytest.raises(ErpError) as exc:
        await client.get("/api/v1/products")
    assert exc.value.code == "APPROVAL_INPUT_INVALID"
    assert counter["n"] == 1


async def test_retries_once_on_timeout():
    state = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth" in request.url.path:
            return httpx.Response(200, json=TOKEN_PAYLOAD)
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"items": [], "total": 0})

    client = _client(handler)
    assert await client.get("/api/v1/products") == {"items": [], "total": 0}
    assert state["n"] == 2


async def test_reauth_then_success_still_works():
    state = {"auth_hits": 0, "data_hits": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth" in request.url.path:
            state["auth_hits"] += 1
            return httpx.Response(200, json=TOKEN_PAYLOAD)
        state["data_hits"] += 1
        if state["data_hits"] == 1:
            return httpx.Response(401, json={"message": "expired"})
        return httpx.Response(200, json={"items": [], "total": 0})

    client = _client(handler)
    assert await client.get("/api/v1/products") == {"items": [], "total": 0}
    assert state["auth_hits"] == 2
    assert state["data_hits"] == 2


async def test_check_auth_forces_a_fresh_login():
    state = {"auth_hits": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth" in request.url.path:
            state["auth_hits"] += 1
            return httpx.Response(200, json=TOKEN_PAYLOAD)
        return httpx.Response(200, json={"items": [], "total": 0})

    client = _client(handler)
    await client.get("/api/v1/products")
    assert state["auth_hits"] == 1
    await client.check_auth()
    assert state["auth_hits"] == 2


pytestmark = pytest.mark.asyncio
