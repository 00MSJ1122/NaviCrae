"""One bounded acquisition session. No arbitrary URL/method or business writes."""

import asyncio
import json
import time
import httpx
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.adapters.erp_normalization import NormalizationAudit, normalize_response
from commerce_hub.modules.integrations.erp_connection import endpoint, own_erp

BASE = "https://47.107.76.124/lingxing-erp"
FINGERPRINT = "7cedaedd5971c645a99c986e21fe0744bd4c7281a68f8220d5326d43f47f795e"
LISTS = {"store-authorizations", "sales-orders", "products", "sales-returns"}
DETAILS = {"sales-orders", "products", "sales-returns"}


class ErpClient:
    max_calls = 20
    max_seconds = 30
    request_seconds = 5
    read_resources = LISTS
    detail_resources = DETAILS

    def __init__(self, settings, transport=None):
        self.settings = settings
        self.base = endpoint(settings)
        from commerce_hub.foundation.tls import teaching_host_context

        self.tls = True if own_erp(settings) else teaching_host_context(settings.erp_ca_file, "ERP_TLS_TRUST_NOT_CONFIRMED")
        self.transport = transport
        self.access_token = ""
        self.refresh_token = ""
        self.calls = 0
        self.started = time.monotonic()
        self.refresh_lock = asyncio.Lock()
        self.normalization = NormalizationAudit()

    async def __aenter__(self):
        self.http = httpx.AsyncClient(
            verify=self.tls, transport=self.transport, follow_redirects=False, trust_env=False
        )
        return self

    async def __aexit__(self, *args):
        await self.http.aclose()
        self.access_token = self.refresh_token = ""

    async def _send(self, method, path, *, body=None, params=None):
        allowed = method == "POST" and path in {
            "/api/auth-server/oauth/access-token",
            "/api/auth-server/oauth/refresh",
        }
        allowed |= method == "GET" and (
            path in {"/healthz", "/api/v1/me"}
            or any(
                path == "/api/v1/" + r
                or (
                    r in self.detail_resources
                    and path.startswith("/api/v1/" + r + "/")
                    and path.rsplit("/", 1)[1].isdigit()
                )
                for r in self.read_resources
            )
        )
        if not allowed:
            raise HubError("ERP_ENDPOINT_DENIED", 409)
        remaining = self.max_seconds - (time.monotonic() - self.started)
        if self.calls >= self.max_calls or remaining <= 0:
            raise HubError("ERP_BATCH_LIMIT", 409)
        self.calls += 1
        headers = (
            {"Authorization": "Bearer " + self.access_token} if method == "GET" and self.access_token else {}
        )
        try:
            async with asyncio.timeout(min(self.request_seconds, remaining)):
                async with self.http.stream(
                    method, self.base + path, json=body, params=params, headers=headers, timeout=min(self.request_seconds, remaining)
                ) as response:
                    if response.status_code in {401, 403, 404}:
                        return response.status_code, None
                    if response.status_code != 200:
                        raise HubError("ERP_HTTP_ERROR", 409)
                    size = 0
                    chunks = []
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 2 * 1024 * 1024:
                            raise HubError("ERP_RESPONSE_LIMIT", 409)
                        chunks.append(chunk)
                    data = json.loads(b"".join(chunks))
                    if not isinstance(data, dict):
                        raise HubError("ERP_ENVELOPE_INVALID", 409)
                    return 200, data
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise HubError("ERP_TRANSPORT_UNAVAILABLE", 409) from None

    async def _authenticate(self, refresh=False):
        s = self.settings
        if not s.erp_username.get_secret_value() or not s.erp_password.get_secret_value():
            raise HubError("ERP_CREDENTIALS_NOT_CONFIGURED", 409)
        body = {"appId": s.erp_username.get_secret_value()}
        body["refreshToken" if refresh else "appSecret"] = (
            self.refresh_token if refresh else s.erp_password.get_secret_value()
        )
        status, data = await self._send(
            "POST", "/api/auth-server/oauth/" + ("refresh" if refresh else "access-token"), body=body
        )
        data = self._unwrap(status, data, coded=True)
        if not isinstance(data.get("access_token"), str) or not isinstance(data.get("refresh_token"), str):
            raise HubError("ERP_ENVELOPE_INVALID", 409)
        self.access_token, self.refresh_token = data["access_token"], data["refresh_token"]

    def _unwrap(self, status, data, coded=False):
        if status in {401, 403, 404}:
            raise HubError("ERP_SOURCE_DENIED", 403)
        if coded:
            if not isinstance(data, dict) or data.get("code") != 0 or not isinstance(data.get("data"), dict):
                raise HubError("ERP_ENVELOPE_INVALID", 409)
            return data["data"]
        return data

    async def _get(self, path, params=None, coded=False, anonymous=False):
        if not anonymous and not self.access_token:
            await self._authenticate()
        token = self.access_token
        status, data = await self._send("GET", path, params=params)
        if status == 401 and not anonymous:
            async with self.refresh_lock:
                if self.access_token == token:
                    await self._authenticate(refresh=True)
            status, data = await self._send("GET", path, params=params)
        result = self._unwrap(status, data, coded)
        if path.startswith("/api/v1/") and path != "/api/v1/me":
            resource = path.removeprefix("/api/v1/")
            if resource.rsplit("/", 1)[-1].isdigit():
                resource = resource.rsplit("/", 1)[0]
            return normalize_response(resource, result, getattr(self, "normalization", None))
        return result

    async def health(self):
        return await self._get("/healthz", anonymous=True)

    async def me(self):
        return await self._get("/api/v1/me", coded=True)

    async def detail(self, resource, row_id):
        if resource not in DETAILS or type(row_id) is not int or row_id <= 0:
            raise HubError("ERP_ENDPOINT_DENIED", 409)
        return await self._get("/api/v1/" + resource + "/" + str(row_id), coded=resource == "sales-returns")

    async def page(self, resource, query=None):
        if resource not in LISTS:
            raise HubError("ERP_ENDPOINT_DENIED", 409)
        query = dict(query or {})
        permitted = (
            {"field", "q", "match"}
            if resource in {"sales-orders", "products"}
            else {"order_id"}
            if resource == "sales-returns"
            else set()
        )
        if set(query) - permitted or (
            resource in {"sales-orders", "products"}
            and (
                query.get("field") != ("order_sn" if resource == "sales-orders" else "sku")
                or query.get("match") != "exact"
                or not query.get("q")
            )
        ):
            raise HubError("ERP_QUERY_DENIED", 409)
        if resource == "sales-returns" and (type(query.get("order_id")) is not int or query["order_id"] <= 0):
            raise HubError("ERP_QUERY_DENIED", 409)
        rows = []
        for offset in (0, 100, 200):
            data = await self._get("/api/v1/" + resource, {**query, "limit": 100, "offset": offset})
            if (
                not isinstance(data.get("items"), list)
                or len(data["items"]) > 100
                or type(data.get("total")) is not int
                or data["total"] < 0
                or data.get("offset") != offset
                or data.get("limit") != 100
                or not all(isinstance(x, dict) for x in data["items"])
            ):
                raise HubError("ERP_ENVELOPE_INVALID", 409)
            rows.extend(data["items"])
            if len(rows) == data["total"]:
                return rows
            if not data["items"] or len(rows) > data["total"]:
                raise HubError("ERP_PAGE_INCOMPLETE", 409)
        raise HubError("ERP_PAGE_LIMIT", 409)
