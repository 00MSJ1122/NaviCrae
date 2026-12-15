"""补货指标纯函数：不碰数据库、不碰网络、不用 float。"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

from commerce_hub.contracts.common import ErrorCode
from commerce_hub.foundation.replenishment_errors import DomainGap

RULES_VERSION = "repl-2.0-whole-piece"

BUCKET_KEYS = ("stock", "reserved", "frozen", "unsellable")


@dataclass(frozen=True)
class DailyRow:
    day: int
    inflow: Decimal
    demand: Decimal
    balance: Decimal

    @property
    def is_shortage(self) -> bool:
        return self.balance < 0

    def as_view(self) -> dict:
        return {
            "day": self.day,
            "inflow": self.inflow,
            "demand": self.demand,
            "balance": self.balance,
            "isShortage": self.is_shortage,
        }


def _dec(value: object) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def available_from_buckets(buckets: Mapping[str, object]) -> Decimal:
    """四桶互斥：可售 = 库存 - 预留 - 冻结 - 不可售。任一桶缺失即缺口，不猜。"""
    values: dict[str, Decimal] = {}
    for name in BUCKET_KEYS:
        raw = buckets.get(name)
        if raw is None:
            raise DomainGap(ErrorCode.MISSING_INVENTORY, detail=name, owner_system="WMS")
        values[name] = _dec(raw)

    if values["stock"] < 0:
        raise DomainGap(ErrorCode.INVALID_INVENTORY, detail="stock_negative", owner_system="WMS")

    available = values["stock"] - values["reserved"] - values["frozen"] - values["unsellable"]
    if available < 0:
        raise DomainGap(ErrorCode.INVALID_INVENTORY, detail="available_negative", owner_system="WMS")
    return available


def normalize_available(value: object) -> Decimal:
    """接 ERP 时直接使用服务端给的可售量，不再二次相减。"""
    if value is None:
        raise DomainGap(ErrorCode.MISSING_INVENTORY, detail="available", owner_system="WMS")
    available = _dec(value)
    if available < 0:
        raise DomainGap(ErrorCode.INVALID_INVENTORY, detail="available_negative", owner_system="WMS")
    return available


def whole_pieces(value: object) -> Decimal:
    """Discrete apparel quantities cover fractional expected demand with a whole piece."""
    return _dec(value).to_integral_value(rounding=ROUND_CEILING)


def net_gap(target: object, available: object, existing_supply: object = 0) -> Decimal:
    if target is None:
        raise DomainGap(ErrorCode.METRIC_NOT_READY, detail="target")
    gap = _dec(target) - _dec(available) - _dec(existing_supply)
    return whole_pieces(gap) if gap > 0 else Decimal("0")


def order_quantity(gap: object, moq: object, pack: object) -> Decimal:
    """缺口为 0 就不补；否则不低于 MOQ，并按整包向上取整。"""
    if pack is None or _dec(pack) <= 0:
        raise DomainGap(ErrorCode.POLICY_PACK_MISSING, detail="pack")
    if moq is None or _dec(moq) < 0:
        raise DomainGap(ErrorCode.POLICY_PACK_MISSING, detail="moq")

    gap_d, moq_d, pack_d = _dec(gap), _dec(moq), _dec(pack)
    if gap_d <= 0:
        return Decimal("0")
    base = max(gap_d, moq_d)
    packs = (base / pack_d).to_integral_value(rounding=ROUND_CEILING)
    return packs * pack_d


def project_daily(
    *,
    available: object,
    daily_demand: object,
    inflows: Mapping[int, object] | None = None,
    horizon_days: int = 10,
) -> list[DailyRow]:
    """按累计需求向上取整分配整件，避免将小于一件的日均量每天放大。"""
    balance = _dec(available)
    demand = _dec(daily_demand)
    inflow_map = {day: _dec(value) for day, value in (inflows or {}).items()}

    rows: list[DailyRow] = []
    cumulative = Decimal(0)
    for day in range(1, horizon_days + 1):
        inflow = inflow_map.get(day, Decimal("0"))
        next_cumulative = whole_pieces(demand * day)
        day_demand = next_cumulative - cumulative
        cumulative = next_cumulative
        balance = balance + inflow - day_demand
        rows.append(DailyRow(day=day, inflow=inflow, demand=day_demand, balance=balance))
    return rows


def first_shortage_day(rows: list[DailyRow]) -> int | None:
    for row in rows:
        if row.is_shortage:
            return row.day
    return None


def resolves_early_shortage(arrival_day: int | None, shortage_day: int | None) -> bool:
    if arrival_day is None or shortage_day is None:
        return False
    return arrival_day <= shortage_day


def amount_of(quantity: object, unit_price: object) -> Decimal:
    return _dec(quantity) * _dec(unit_price)
