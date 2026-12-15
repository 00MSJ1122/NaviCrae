"""ERP 写适配器：只建草稿 + 提交审批，不做决定、不下单、不付款。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from commerce_hub.foundation.replenishment_errors import AppError, ErpConflict
from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient


@dataclass(frozen=True)
class PurchasePlan:
    sku: str
    supplier_name: str
    warehouse_name: str
    quantity: Decimal
    unit_price: Decimal
    purchase_user: str
    currency: str | None = None
    planned_arrival: str | None = None
    tax_rate: float | None = None
    freight: Decimal | None = None
    other_fee: Decimal | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    source_plan_no: str | None = None
    store_id: int | None = None
    store_name: str | None = None
    warehouse_id: int | None = None

    @property
    def amount(self) -> Decimal:
        if self.freight is None or self.other_fee is None:
            raise AppError('PROCUREMENT_FIELDS_REQUIRED', '运费和其他费用未知，请人工填写', 409)
        return self.quantity * self.unit_price + self.freight + self.other_fee


@dataclass(frozen=True)
class ActionReceipt:
    po_id: int | None
    order_sn: str
    status: str
    idempotent: bool = False
    approval_no: str | None = None
    plan_id: int | None = None
    plan_no: str | None = None

    def evolve(self, **kwargs: Any) -> ActionReceipt:
        return replace(self, **kwargs)


class ErpActionAdapter:
    def __init__(self, client: ErpClient, write_enabled: bool | None = None) -> None:
        self._c = client
        self._enabled = write_enabled

    def _guard(self) -> None:
        enabled = self._c.settings.ERP_WRITE_ENABLED if self._enabled is None else self._enabled
        if not enabled:
            raise AppError(
                "ERP_WRITE_DISABLED",
                "写路径未开启（ERP_WRITE_ENABLED=false），不允许提交 ERP",
                403,
            )

    async def create_plan(self, plan: PurchasePlan, execution_key: str) -> dict[str, Any]:
        """Publish the platform-approved quantities as an ERP purchase plan."""
        self._guard()
        plan_no = f"RPA-PLAN-{execution_key}"
        body = {
            **_plan_fields(plan.extra),
            "recommendation_no": plan_no,
            "sku": plan.sku,
            "suggested_qty": _whole(plan.quantity),
        }
        if getattr(self._c.settings, 'ERP_CONNECTION_ID', 'TEACHING_ERP') != 'TEACHING_ERP':
            body.update({k: v for k, v in {'store_id': plan.store_id, 'store_name': plan.store_name, 'warehouse_id': plan.warehouse_id}.items() if v is not None})
        try:
            payload = await self._c.post("/api/v1/replenishment", body)
            data = _unwrap(payload)
        except ErpConflict:
            payload = await self._c.get(
                "/api/v1/replenishment",
                {"recommendation_no": plan_no, "field": "recommendation_no", "match": "exact"},
            )
            rows = [r for r in _unwrap(payload).get("items", []) if r.get("recommendation_no") == plan_no]
            if len(rows) != 1:
                raise AppError("ERP_PLAN_IDENTITY_MISMATCH", "采购计划身份无法核对", 409) from None
            data = rows[0]
        _check_plan(data, plan_no, plan)
        return {"id": int(data["id"]), "planNo": plan_no}

    async def reconcile_plan(self, plan: PurchasePlan, execution_key: str) -> dict[str, Any] | None:
        plan_no = f"RPA-PLAN-{execution_key}"
        payload = await self._c.get(
            "/api/v1/replenishment",
            {"recommendation_no": plan_no, "field": "recommendation_no", "match": "exact"},
        )
        rows = [r for r in _unwrap(payload).get("items", []) if r.get("recommendation_no") == plan_no]
        if not rows:
            return None
        if len(rows) != 1:
            raise AppError("ERP_PLAN_IDENTITY_MISMATCH", "采购计划身份无法核对", 409)
        _check_plan(rows[0], plan_no, plan)
        return {"id": int(rows[0]["id"]), "planNo": plan_no}

    async def create(self, plan: PurchasePlan, execution_key: str) -> ActionReceipt:
        self._guard()
        if any(v is None or v == '' for v in [plan.currency, plan.purchase_user, plan.tax_rate, plan.freight, plan.other_fee, plan.planned_arrival]):
            raise AppError('PROCUREMENT_FIELDS_REQUIRED', '采购员、币种、预计到货、税率、运费和其他费用须明确填写', 409)
        order_sn = f"RPA-{execution_key}"
        body = {
            "order_sn": order_sn,
            "custom_order_sn": order_sn,
            "supplier_name": plan.supplier_name,
            "warehouse_name": plan.warehouse_name,
            "purchase_currency": plan.currency,
            "purchase_user": plan.purchase_user,
            "planned_arrival": plan.planned_arrival,
            "tax_rate": plan.tax_rate,
            "freight": _num(plan.freight),
            "other_fee": _num(plan.other_fee),
            "amount": _money(plan.amount),
            "status_text": "待提交",
            "remark": f"execution_key={order_sn}; 来源=补货Agent MVP",
            "item_list": [
                {
                    "sku": plan.sku,
                    "quantity": _whole(plan.quantity),
                    "unit_price": _num(plan.unit_price),
                }
            ],
        }
        if plan.source_plan_no:
            body["source_plan_no"] = plan.source_plan_no
        if getattr(self._c.settings, 'ERP_CONNECTION_ID', 'TEACHING_ERP') != 'TEACHING_ERP':
            body.update({k: v for k, v in {'store_id': plan.store_id, 'store_name': plan.store_name, 'warehouse_id': plan.warehouse_id}.items() if v is not None})
        try:
            payload = await self._c.post("/api/v1/purchase-orders", body)
        except ErpConflict as exc:
            message = exc.message or ""
            if "采购员" in message:
                raise AppError("ERP_PREREQUISITE_MISSING", "采购员必填，请先补 purchase_user", 409) from exc
            if "UNIQUE" in message or "order_sn" in message:
                hit = await self._c.get(
                    "/api/v1/purchase-orders", {"order_sn": order_sn, "field": "order_sn", "match": "exact"}
                )
                row = _exact(hit, order_sn, plan=plan)
                if row:
                    if row.get("status_text") != "待提交":
                        raise AppError("ERP_ALREADY_SUBMITTED_RECONCILE", "采购单已不是草稿，须只读核对", 409)
                    return ActionReceipt(
                        int(row["id"]), order_sn, str(row.get("status_text") or "待提交"), True
                    )
            raise AppError("ERP_STATE_CONFLICT", message, 409) from exc

        data = _unwrap(payload)
        if data.get("order_sn", order_sn) != order_sn:
            raise AppError("ERP_IDENTITY_MISMATCH", "采购单身份不匹配", 409)
        return ActionReceipt(
            po_id=int(data["id"]),
            order_sn=str(data.get("order_sn") or order_sn),
            status=str(data.get("status_text") or "待提交"),
        )

    async def submit(self, receipt: ActionReceipt) -> ActionReceipt:
        self._guard()
        if receipt.po_id is None:
            raise AppError("ERP_STATE_CONFLICT", "缺少采购单 id，无法提交审批", 409)
        payload = await self._c.post(f"/api/v1/workflows/purchase-orders/{receipt.po_id}/submit", {})
        data = _unwrap(payload)
        if data.get("id") != receipt.po_id or data.get("order_sn") != receipt.order_sn:
            raise AppError("ERP_IDENTITY_MISMATCH", "提交回执的采购单身份不匹配", 409)
        status = str(data.get("status_text") or "")
        if status not in {"待审核", "审核通过", "已审核", "已提交"}:
            raise AppError("ERP_SUBMIT_UNCONFIRMED", "提交状态未确认", 409)
        approval_no = await self._approval_no(data, receipt.order_sn)
        return receipt.evolve(status=status, approval_no=approval_no)

    async def _approval_no(self, data: dict[str, Any], order_sn: str) -> str:
        payload = await self._c.get(
            "/api/v1/approvals",
            {"business_no": order_sn, "business_type": "采购单", "field": "business_no", "match": "exact"},
        )
        rows = [
            r
            for r in _unwrap(payload).get("items", [])
            if r.get("business_no") == order_sn and r.get("business_type") == "采购单" and r.get("request_no")
        ]
        hint = _first_approval_no(data)
        if hint:
            rows = [r for r in rows if r["request_no"] == hint]
        if len(rows) != 1:
            raise AppError("ERP_APPROVAL_UNCONFIRMED", "ERP 审批记录无法核对", 409)
        return str(rows[0]["request_no"])

    async def reconcile(self, execution_key: str, *, po_id=None, plan=None) -> dict[str, Any]:
        order_sn = f"RPA-{execution_key}"
        hit = await self._c.get(
            "/api/v1/purchase-orders", {"order_sn": order_sn, "field": "order_sn", "match": "exact"}
        )
        row = _exact(hit, order_sn, po_id=po_id, plan=plan)
        if not row:
            return {"state": "UNKNOWN", "order_sn": order_sn}
        status = str(row.get("status_text") or "")
        state = (
            "DRAFT"
            if status == "待提交"
            else "SUBMITTED"
            if status in {"待审核", "审核通过", "已审核", "已提交"}
            else "UNKNOWN"
        )
        return {
            "state": state,
            "order_sn": order_sn,
            "po_id": int(row["id"]),
            "erp_status": status,
            "approval_no": await self._approval_no(row, order_sn) if state == "SUBMITTED" else None,
        }

    async def void(self, po_id: int) -> dict[str, Any]:
        self._guard()
        payload = await self._c.post(f"/api/v1/workflows/purchase-orders/{po_id}/void", {})
        return _unwrap(payload)


def _unwrap(payload: Any) -> dict[str, Any]:
    """ERP 工作流接口返回 {code,message,data}，资源接口直接返回本体。"""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            return data
        return payload
    return {}


def _first_approval_no(data: dict[str, Any]) -> str | None:
    for key in ("approval_no", "request_no", "approvalNo"):
        if data.get(key):
            return str(data[key])
    approval = data.get("approval")
    if isinstance(approval, dict) and approval.get("request_no"):
        return str(approval["request_no"])
    return None


def _num(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _whole(value: Any) -> int:
    number = Decimal(str(value))
    if not number.is_finite() or number < 0 or number != number.to_integral_value():
        raise AppError("ERP_PLAN_INVALID", "采购数量及天数必须是非负整数", 400)
    return int(number)


def _plan_fields(extra: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for key in ("daily_sales", "lead_days", "safety_days", "moq", "suggested_purchase_date", "stockout_date"):
        value = extra.get(key)
        if value is None:
            continue
        if key in {"lead_days", "safety_days", "moq"}:
            value = _whole(value)
        elif key == "daily_sales":
            value = float(value)
            from math import isfinite

            if not isfinite(value) or value < 0:
                raise AppError("ERP_PLAN_INVALID", "日均销量必须是非负数", 400)
        result[key] = value
    return result


def _check_plan(data, plan_no, plan):
    try:
        matches = (
            data.get("recommendation_no") == plan_no
            and data.get("sku") == plan.sku
            and Decimal(str(data.get("suggested_qty", -1))) == plan.quantity
            and int(data.get("id") or 0) > 0
        )
    except (InvalidOperation, ValueError, TypeError):
        matches = False
    if not matches:
        raise AppError("ERP_PLAN_MISMATCH", "采购计划与已审批建议不一致", 409)


def _money(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def _exact(payload, order_sn, *, po_id=None, plan=None):
    rows = [r for r in (_unwrap(payload).get("items") or []) if r.get("order_sn") == order_sn]
    if len(rows) > 1:
        raise AppError("ERP_IDENTITY_AMBIGUOUS", "采购单身份存在多条匹配", 409)
    if not rows:
        return None
    row = rows[0]
    if po_id is not None and int(row["id"]) != int(po_id):
        raise AppError("ERP_IDENTITY_MISMATCH", "采购单ID不匹配", 409)
    if plan is not None:
        # Conflict recovery requires the ERP to expose the frozen commercial parameters.
        expected = {
            "supplier_name": plan.supplier_name,
            "warehouse_name": plan.warehouse_name,
            "purchase_currency": plan.currency,
            "planned_arrival": plan.planned_arrival,
        }
        if plan.source_plan_no:
            expected["source_plan_no"] = plan.source_plan_no
        if any(row.get(k) != v for k, v in expected.items()):
            raise AppError("ERP_PLAN_MISMATCH", "采购单参数无法核对", 409)
        items = row.get("item_list") or []
        if (
            len(items) != 1
            or items[0].get("sku") != plan.sku
            or Decimal(str(items[0].get("quantity", -1))) != plan.quantity
            or Decimal(str(items[0].get("unit_price", -1))) != plan.unit_price
            or Decimal(str(row.get("amount", -1))) != plan.amount.quantize(Decimal("0.01"))
        ):
            raise AppError("ERP_PLAN_MISMATCH", "采购单明细与冻结建议不同", 409)
    return row
