"""ERP 读客户端：全项目唯一的 ERP 出口（读）。

守住六条不变量见实施文档 §4.11.2；这里只做归一，不做业务判断。
"""

from __future__ import annotations

import asyncio
import ssl
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from commerce_hub.contracts.common import ErrorCode
from commerce_hub.foundation.replenishment_errors import AppError, DomainGap, ErpConflict, ErpError
from commerce_hub.modules.integrations.adapters.replenishment.erp_errors import to_error
from commerce_hub.bootstrap.replenishment_settings import Settings
from commerce_hub.modules.integrations.adapters.erp_normalization import (
    NormalizationAudit,
    decimal_value,
    integer,
    normalize_response,
    normalize_rows,
    timestamp,
)

TRANSIT_STATUSES = ("待下单", "待到货")
RETRY_BACKOFF = 0.3
SCAN_WINDOW_DAYS = 90
MAX_SCAN_PAGES = 40
PURCHASE_WINDOW_DAYS = 180


class ErpClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        self._s = settings
        self._own = http is None
        self._http = http or httpx.AsyncClient(
            verify=ssl.create_default_context(cafile=settings.ERP_CA_FILE) if settings.ERP_CA_FILE else True,
            timeout=settings.ERP_TIMEOUT_READ,
            follow_redirects=False,
            trust_env=False,
        )
        self._token: str | None = None
        self._expires_at: float = 0.0
        self.snapshot_mode: str = "FIXTURE"
        self.snapshot_id: str | None = None
        self.normalization = NormalizationAudit()

    # ---------- 基础 ----------

    @property
    def settings(self) -> Settings:
        return self._s

    async def check_auth(self) -> None:
        """强制走一次登录，供探活脚本使用。"""
        await self._access_token(force=True)

    def _url(self, path: str) -> str:
        base = str(self._s.ERP_BASE_URL).rstrip("/")
        return f"{base}/{path.lstrip('/')}"

    async def aclose(self) -> None:
        if self._own:
            await self._http.aclose()

    async def _access_token(self, force: bool = False) -> str:
        now = time.monotonic()
        if not force and self._token and now < self._expires_at - 200:
            return self._token
        resp = await self._http.post(
            self._url("/api/auth-server/oauth/access-token"),
            json={"appId": self._s.ERP_APP_ID, "appSecret": self._s.ERP_APP_SECRET.get_secret_value()},
            timeout=self._s.ERP_TIMEOUT_WRITE,
        )
        if resp.status_code >= 400:
            raise to_error(resp.status_code, _safe_json(resp))
        data = (_safe_json(resp) or {}).get("data") or {}
        token = data.get("access_token")
        if not token:
            raise ErpError("ERP_AUTH_FAILED", "响应里没有 access_token", resp.status_code)
        self._token = token
        self._expires_at = now + float(data.get("expires_in", 7200))
        return token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        auth: bool = True,
        retry: bool = True,
    ) -> Any:
        headers = {}
        if auth:
            headers["Authorization"] = f"Bearer {await self._access_token()}"
        timeout = self._s.ERP_TIMEOUT_WRITE if method != "GET" else self._s.ERP_TIMEOUT_READ
        try:
            resp = await self._http.request(
                method, self._url(path), params=params, json=json, headers=headers, timeout=timeout
            )
        except httpx.TimeoutException as exc:
            if retry and method == "GET":
                await asyncio.sleep(RETRY_BACKOFF)
                return await self._request(method, path, params=params, json=json, auth=auth, retry=False)
            raise ErpError("ERP_BUSY", f"ERP 超时：{exc}", 503) from exc

        if resp.status_code == 401 and auth and retry:
            self._token = None
            return await self._request(method, path, params=params, json=json, auth=auth, retry=False)
        if (resp.status_code == 429 or resp.status_code >= 500) and retry and method == "GET":
            await asyncio.sleep(RETRY_BACKOFF)
            return await self._request(method, path, params=params, json=json, auth=auth, retry=False)
        if resp.status_code >= 400:
            raise to_error(resp.status_code, _safe_json(resp))
        return _safe_json(resp)

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        data = await self._request("GET", path, params=params)
        return normalize_response(path.removeprefix("/api/v1/"), data, self.normalization)

    async def post(self, path: str, json: dict[str, Any] | None = None) -> Any:
        return await self._request("POST", path, json=json)

    async def get_all(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        limit = self._s.ERP_PAGE_LIMIT
        while True:
            page = await self.get(path, {**(params or {}), "limit": limit, "offset": offset})
            items = list(page.get("items") or [])
            total = page.get("total")
            rows.extend(items)
            if total is not None and len(rows) >= int(total):
                return rows[: int(total)]
            if not items:
                return rows
            offset += len(items)
            await asyncio.sleep(0.2)

    # ---------- 归一读接口 ----------

    async def balances(self, sku: str) -> dict[str, Any]:
        rows = await self.get_all("/api/v1/stock/balances", {"sku": sku})
        rows = normalize_rows("stock/balances", rows)
        stock = available = Decimal("0")
        defective = unsellable = Decimal("0")
        buckets_complete = True
        matched = 0
        for row in rows:
            if str(row.get("sku")) != sku:
                continue
            matched += 1
            stock_value = _dec_or_none(row.get("quantity"))
            if stock_value is None:
                raise DomainGap(ErrorCode.MISSING_INVENTORY, detail="quantity", owner_system="ERP")
            stock += stock_value
            raw_available = _dec_or_none(row.get("available"))
            if raw_available is None:
                raise DomainGap(ErrorCode.MISSING_INVENTORY, detail="available", owner_system="ERP")
            available += raw_available
            defect, other = _dec_or_none(row.get("defective")), _dec_or_none(row.get("unavailable_other"))
            if defect is None or other is None:
                buckets_complete = False
            else:
                defective += defect
                unsellable += other
        if not matched:
            raise DomainGap(ErrorCode.MISSING_INVENTORY, detail="no matching stock row", owner_system="ERP")
        if available > stock:
            raise DomainGap(ErrorCode.INVALID_INVENTORY, detail="available>quantity", owner_system="ERP")
        return {
            "stock": stock,
            "available": available,
            "defective": defective if buckets_complete else None,
            "unsellable": defective + unsellable if buckets_complete else None,
            "rows": matched,
        }

    async def open_purchases(
        self,
        sku: str,
        as_of: str | None = None,
        created_before: str | None = None,
    ) -> dict[str, Any]:
        """在途只看待下单/待到货；服务端强制要按日期窗口查，否则大表直接 503。"""
        date_to = (as_of or datetime.now(UTC).date().isoformat())[:10]
        date_from = (date.fromisoformat(date_to) - timedelta(days=PURCHASE_WINDOW_DAYS)).isoformat()
        rows, truncated = await self._get_all_capped(
            "/api/v1/purchase-orders",
            {"date_from": date_from, "date_to": date_to},
            MAX_SCAN_PAGES,
        )
        rows = normalize_rows("purchase-orders", rows)
        cutoff = _parse_ts(created_before) if created_before else None
        pending = Decimal("0")
        complete = not truncated
        arrivals: list[str] = []
        for row in rows:
            if row.get("sku") is None and not row.get("item_list"):
                # No SKU key means the row cannot prove either inclusion or absence.
                if row.get("status_text") in TRANSIT_STATUSES:
                    complete = False
                continue
            if not _row_matches(row, sku):
                continue
            if row.get("status_text") not in TRANSIT_STATUSES:
                if row.get("status_text") not in {"已取消", "已作废", "已完成", "已收货", "待审核", "待提交"}:
                    complete = False
                continue
            created = _parse_ts(row.get("created_at") or row.get("order_time"))
            if cutoff is not None and created is None:
                complete = False
                continue
            if cutoff is not None and created is not None and created > cutoff:
                continue  # asOf 之后才建的单，不算当时在途
            lines = row.get("item_list") or []
            matched_lines = [line for line in lines if line.get("sku") == sku]
            if lines and not matched_lines:
                complete = False
                continue
            quantities = (
                [_dec_or_none(line.get("pending_qty")) for line in matched_lines]
                if len(lines) > 1
                else [
                    _dec_or_none(
                        matched_lines[0].get("pending_qty", row.get("pending_qty"))
                        if matched_lines
                        else row.get("pending_qty")
                    )
                ]
            )
            if any(value is None or value < 0 for value in quantities):
                complete = False
            else:
                pending += sum((value for value in quantities if value is not None), Decimal(0))
            if row.get("planned_arrival"):
                arrivals.append(str(row["planned_arrival"]))
        return {"pending_qty": pending if complete else None, "arrivals": sorted(arrivals)}

    async def products(self, sku: str) -> dict[str, Any]:
        rows = await self.get_all("/api/v1/products", {"sku": sku})
        rows = normalize_rows("products", rows)
        matched = [row for row in rows if str(row.get("sku")) == sku]
        if not matched:
            raise AppError("ERP_RESOURCE_NOT_FOUND", f"ERP 中没有 SKU {sku}", 404)
        if len(matched) != 1:
            raise AppError("ERP_IDENTITY_AMBIGUOUS", f"ERP 中 SKU {sku} 存在多条主数据", 409)
        row = matched[0]
        return {
            "sku": row.get("sku"),
            "moq": _int_or_none(row.get("moq")),
            "pack": _int_or_none(row.get("default_carton_qty")),
            "lead_days": _int_or_none(row.get("procurement_lead_days")),
            "unit_cost": _dec_or_none(row.get("cost")),
            "supplier_name": row.get("supplier_name"),
            "warehouse": row.get("warehouse_name"),
            "currency": row.get("cost_currency"),
        }

    async def replenishment(self, sku: str) -> dict[str, Any]:
        rows = await self.get_all("/api/v1/replenishment", {"sku": sku})
        rows = normalize_rows("replenishment", rows)
        rows = [row for row in rows if row.get("sku") == sku]
        if not rows:
            return {}  # No matching board means unknown inputs, available for manual completion.
        row = max(rows, key=lambda r: int(r.get("id") or 0))
        return {
            "daily_sales": _dec_or_none(row.get("daily_sales")),
            "safety_days": _int_or_none(row.get("safety_days")),
            "platform_lead_days": _int_or_none(row.get("lead_days")),
            "platform_moq": _int_or_none(row.get("moq")),
            "suggested_qty": _dec_or_none(row.get("suggested_qty")),
            "recommendation_no": row.get("recommendation_no"),
            "status_text": row.get("status_text"),
            "stockout_date": row.get("stockout_date"),
            "suggested_purchase_date": row.get("suggested_purchase_date"),
        }

    async def inbound_quality(self, sku: str, as_of: str | None = None) -> dict[str, Any]:
        """近 90 天质检次品率：服务端不认 sku，只能按日期窗口拉取后客户端筛。"""
        date_to = (as_of or datetime.now(UTC).date().isoformat())[:10]
        date_from = (date.fromisoformat(date_to) - timedelta(days=SCAN_WINDOW_DAYS)).isoformat()
        rows, truncated = await self._get_all_capped(
            "/api/v1/inbound-orders",
            {"date_from": date_from, "date_to": date_to},
            MAX_SCAN_PAGES,
        )
        rows = normalize_rows("inbound-orders", rows)
        inspected = defective = 0
        inspected_known = defective_known = not truncated
        matched = False
        for row in rows:
            if not row.get("sku") and (not row.get("item_list") or any(
                not isinstance(line, dict) or not line.get("sku") for line in row.get("item_list", [])
            )):
                inspected_known = defective_known = False
            lines = [line for line in (row.get("item_list") or []) if str(line.get("sku")) == sku]
            if not lines and str(row.get("sku")) == sku:
                lines = [row]
            for line in lines:
                matched = True
                # Header quantities are usable only for an unambiguous single SKU document.
                parent = row if len(row.get("item_list") or []) == 1 else {}
                tested = _int_or_none(line.get("inspected_qty", parent.get("inspected_qty")))
                bad = _int_or_none(line.get("defective_qty", parent.get("defective_qty")))
                if tested is None or tested < 0:
                    inspected_known = False
                else:
                    inspected += tested
                if bad is None or bad < 0:
                    defective_known = False
                else:
                    defective += bad
        if inspected_known and defective_known and defective > inspected:
            defective_known = False
        return {
            "inspected": inspected if inspected_known and matched else None,
            "defective": defective if defective_known and matched else None,
            "truncated": truncated,
        }

    async def _get_all_capped(
        self, path: str, params: dict[str, Any], max_pages: int
    ) -> tuple[list[dict[str, Any]], bool]:
        rows: list[dict[str, Any]] = []
        offset = 0
        for _ in range(max_pages):
            page = await self.get(path, {**params, "limit": self._s.ERP_PAGE_LIMIT, "offset": offset})
            items = list(page.get("items") or [])
            rows.extend(items)
            total = page.get("total")
            if total is not None and offset + len(items) >= int(total):
                return rows, False
            if not items:
                return rows, False
            offset += len(items)
            await asyncio.sleep(0.2)
        return rows, True

    async def customer_voice(self, limit: int = 100) -> dict[str, Any]:
        payload = await self.get("/api/v1/customer-voice", {"kind": "reviews", "limit": min(limit, 100)})
        summary = payload.get("summary") or {}
        return {
            "count": _int_or_none(summary.get("count")),
            "low_rating_ratio": _dec_or_none(summary.get("low_rating_ratio")),
            "average_rating": _dec_or_none(summary.get("average_rating")),
            "distribution": summary.get("distribution") or {},
        }

    # ---------- 快照（单槽位，失败即降级） ----------

    async def try_snapshot(self) -> dict[str, Any] | None:
        if not self._s.ERP_SNAPSHOT_ENABLED:
            self.snapshot_mode = "DEGRADED"
            return None
        try:
            payload = await self.post("/api/v1/warehouse-export", json={})
        except ErpConflict:
            self.snapshot_mode = "DEGRADED"
            return None
        self.snapshot_mode = "LIVE"
        self.snapshot_id = str((payload or {}).get("snapshot_id") or "") or None
        return payload


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return {"message": resp.text[:200]}


def _dec_or_none(value: Any) -> Decimal | None:
    return decimal_value(value)


def _int_or_none(value: Any) -> int | None:
    return integer(value)


def _parse_ts(value: Any) -> datetime | None:
    normalized = timestamp(value)
    return datetime.fromisoformat(normalized.replace("Z", "+00:00")) if normalized else None


def _row_matches(row: dict[str, Any], sku: str) -> bool:
    row_sku = row.get("sku")
    if row_sku is not None:
        return str(row_sku) == sku
    items = row.get("item_list")
    if not items:
        return True
    return any(str(item.get("sku")) == sku for item in items)
