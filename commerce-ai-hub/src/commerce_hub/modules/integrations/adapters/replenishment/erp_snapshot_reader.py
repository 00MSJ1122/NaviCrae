"""ERP 实盘快照源：启动时预热一次，之后每次分析都读内存，不打网络。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Any

from commerce_hub.contracts.common import SnapshotMode
from commerce_hub.foundation.replenishment_errors import AppError
from commerce_hub.modules.domain.replenishment_ports import SkuSnapshot, SnapshotRef
from commerce_hub.modules.domain.replenishment_inputs import INPUT_POLICY_VERSION, input_state
from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
from commerce_hub.modules.integrations.adapters.replenishment.fixture_source import canonical_hash
from commerce_hub.modules.integrations.adapters.erp_normalization import (
    VERSION,
    business_date,
    currency,
    number,
    source_datetime,
)


def _as_of_datetime(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.combine(datetime.fromisoformat(value[:10]).date(), time.min, tzinfo=UTC)


def _plain(value: Any) -> Any:
    """payload 要能算 hash（json 序列化），Decimal / 日期统一转字符串。"""
    if isinstance(value, Decimal):
        return number(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


@dataclass
class ErpSnapshotReader:
    """把 ERP 读接口拼成 SkuSnapshot；预热失败就降级，不假装有数据。"""

    client: ErpClient
    skus: tuple[str, ...]
    as_of: str | datetime | None = "2026-09-30"
    mode: SnapshotMode = SnapshotMode.LIVE
    _cache: dict[str, SkuSnapshot] = field(default_factory=dict)
    _payload: dict[str, Any] = field(default_factory=dict)
    _ref: SnapshotRef | None = None
    _warm_error: str | None = None
    errors: dict[str, str] = field(default_factory=dict)

    # ---------- 预热 ----------

    async def warm(self) -> SnapshotRef:
        rows: dict[str, Any] = {}
        snapshots: dict[str, SkuSnapshot] = {}
        errors: list[str] = []
        self.errors = {}
        for sku in self.skus:
            try:
                payload, snapshot = await self._fetch(sku)
            except Exception as exc:  # noqa: BLE001 - 单 SKU 失败不拖垮整批
                errors.append(f"{sku}: {type(exc).__name__}: {exc}")
                self.errors[sku] = str(getattr(exc, "code", type(exc).__name__))
                continue
            rows[sku] = payload
            snapshots[sku] = snapshot
        if not snapshots:
            self._warm_error = "；".join(errors) or "ERP 预热失败"
            raise AppError("ERP_UNREACHABLE", f"ERP 预热失败：{self._warm_error}", 503)

        self._payload = rows
        self._cache = snapshots
        manifest = canonical_hash(rows)
        self._ref = SnapshotRef(
            snapshot_id=manifest[:26],
            manifest_hash=manifest,
            as_of=_as_of_datetime(self.as_of),
            mode=self.mode,
            source="erp:live",
        )
        return self._ref

    async def _fetch(self, sku: str) -> tuple[dict[str, Any], SkuSnapshot]:
        as_of_text = None
        if self.as_of is not None:
            parsed_asof = _as_of_datetime(self.as_of)
            assert parsed_asof is not None
            as_of_text = parsed_asof.date().isoformat()
        product = await self.client.products(sku)
        try:
            stock = await self.client.balances(sku)
        except Exception as exc:
            if str(getattr(exc, "code", "")) != "MISSING_INVENTORY":
                raise
            stock = {"stock": None, "available": None}
        purchases = await self.client.open_purchases(
            sku,
            as_of=as_of_text,
            created_before=None if as_of_text is None else f"{as_of_text}T23:59:59+00:00",
        )
        board = await self.client.replenishment(sku)
        quality = await self.client.inbound_quality(sku, as_of=as_of_text)

        lead_days = product.get("lead_days")
        if lead_days in (None, ""):
            lead_days = board.get("platform_lead_days")
        lead_days = int(Decimal(str(lead_days))) if input_state("leadDays", lead_days) == "READY" else None
        safety_raw = board.get("safety_days")
        safety_days = int(Decimal(str(safety_raw))) if input_state("safetyDays", safety_raw) == "READY" else None
        daily_raw = board.get("daily_sales")
        daily = Decimal(str(daily_raw)) if input_state("dailyDemand", daily_raw) == "READY" else None
        pending_raw = purchases.get("pending_qty")
        pending = Decimal(str(pending_raw)) if input_state("existingSupply", pending_raw) == "READY" else None
        pack_raw = product.get("pack")
        pack = Decimal(str(pack_raw)) if input_state("pack", pack_raw) == "READY" else None
        arrivals = sorted({normalized for value in purchases.get("arrivals") or []
                           if (normalized := source_datetime(value)) is not None})
        arrival_day = None
        if arrivals and self.as_of is not None:
            earliest = datetime.fromisoformat(str(arrivals[0]).replace(" ", "T"))
            parsed_asof = _as_of_datetime(self.as_of)
            assert parsed_asof is not None
            arrival_day = max((earliest.date() - parsed_asof.date()).days, 0)

        payload = _plain(
            {
                "sku": sku,
                "warehouse": product.get("warehouse"),
                "available": _plain(stock.get("available")),
                "stock": _plain(stock.get("stock")),
                "existingSupply": pending,
                "arrivals": arrivals,
                "dailySales": daily,
                "leadDays": lead_days,
                "safetyDays": safety_days,
                "moq": product.get("moq"),
                "pack": number(pack),
                "normalizationVersion": VERSION,
                "inputPolicyVersion": INPUT_POLICY_VERSION,
                "unitCost": number(product.get("unit_cost")),
                "currency": currency(product.get("currency")),
                "supplierName": product.get("supplier_name"),
                "inspected": quality.get("inspected"),
                "defective": quality.get("defective"),
                "truncated": quality.get("truncated", False),
                "defect": {
                    "inspected": quality.get("inspected"),
                    "defective": quality.get("defective"),
                    "truncated": bool(quality.get("truncated") or False),
                },
                "platformSuggestion": board.get("suggested_qty"),
                "platformMoq": board.get("platform_moq"),
                "stockoutDate": business_date(board.get("stockout_date")),
                "suggestedPurchaseDate": business_date(board.get("suggested_purchase_date")),
            }
        )
        snapshot = SkuSnapshot(
            sku=sku,
            warehouse=payload["warehouse"],
            available=None if payload["available"] is None else Decimal(payload["available"]),
            existing_supply=pending,
            daily_demand=daily,
            lead_days=lead_days,
            safety_days=safety_days,
            moq=None if product.get("moq") is None else Decimal(str(product["moq"])),
            pack=pack,
            unit_cost=None if product.get("unit_cost") is None else Decimal(str(product["unit_cost"])),
            supplier_name=product.get("supplier_name"),
            arrival_day=arrival_day,
            first_shortage_day=None,  # 由投影算出，不采信外部字段
            quality={},  # 客诉成熟订单口径未接入：留空 → 不设质量门禁，写进限制
            buckets=None,
            extra=payload,
        )
        return payload, snapshot

    # ---------- 端口 ----------

    def bind(self) -> SnapshotRef:
        if self._ref is None:
            raise AppError("SNAPSHOT_NOT_READY", "ERP 快照尚未预热", 503)
        return self._ref

    def list_skus(self) -> list[str]:
        return list(self._cache)

    def load(self, sku: str) -> SkuSnapshot:
        snapshot = self._cache.get(sku)
        if snapshot is None:
            raise AppError("SNAPSHOT_NOT_FOUND", f"快照中没有 SKU {sku}", 404)
        return snapshot

    @property
    def warm_error(self) -> str | None:
        return self._warm_error

    @property
    def payload(self) -> dict[str, Any]:
        return self._payload


__all__ = ["ErpSnapshotReader"]
