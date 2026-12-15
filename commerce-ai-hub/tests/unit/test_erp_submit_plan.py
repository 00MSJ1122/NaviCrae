import asyncio
from decimal import Decimal
from types import SimpleNamespace
import pytest
from commerce_hub.modules.execution.adapters.actions.erp import ErpActionAdapter, PurchasePlan
from commerce_hub.foundation.replenishment_errors import AppError, ErpConflict


def purchase(**kwargs):
    explicit = {'currency': 'CNY', 'planned_arrival': '2026-12-01', 'tax_rate': 0,
                'freight': Decimal('0'), 'other_fee': Decimal('0'), **kwargs}
    return PurchasePlan("SKU-REAL", "供应商", "华东仓", Decimal("72"), Decimal("68"), "planner", **explicit)


def test_missing_fees_block_purchase_before_any_write():
    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)
        async def post(self, *args):
            pytest.fail('missing amounts must be blocked before any ERP write')
    with pytest.raises(AppError) as error:
        asyncio.run(ErpActionAdapter(Client()).create(purchase(freight=None), 'missing-fee'))
    assert error.value.code == 'PROCUREMENT_FIELDS_REQUIRED'


def test_plan_and_order_use_approved_values_and_share_source_number():
    sent = []

    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def post(self, url, body):
            sent.append((url, body))
            if url == "/api/v1/replenishment":
                return {"id": 10, **body}
            return {"id": 20, **body}

    async def run():
        adapter = ErpActionAdapter(Client())
        plan = await adapter.create_plan(purchase(), "approved-v1")
        result = await adapter.create(purchase(source_plan_no=plan["planNo"]), "approved-v1")
        assert result.po_id == 20

    asyncio.run(run())
    assert sent[0][1]["suggested_qty"] == 72
    assert sent[1][1]["source_plan_no"] == sent[0][1]["recommendation_no"]
    assert sent[1][1]["item_list"] == [{"sku": "SKU-REAL", "quantity": 72, "unit_price": "68"}]
    assert sent[1][1]["amount"] == "4896.00"


def test_conflicting_plan_must_match_the_frozen_quantity():
    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def post(self, url, body):
            raise ErpConflict("ERP_STATE_CONFLICT", "UNIQUE", 409)

        async def get(self, url, params):
            return {
                "items": [
                    {"id": 10, "recommendation_no": "RPA-PLAN-key", "sku": "SKU-REAL", "suggested_qty": 999}
                ]
            }

    with pytest.raises(AppError, match="采购计划与已审批建议不一致"):
        asyncio.run(ErpActionAdapter(Client()).create_plan(purchase(), "key"))


def test_closed_write_switch_blocks_plan_before_any_request():
    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=False)

        async def post(self, *args):
            raise AssertionError("external request")

    with pytest.raises(AppError):
        asyncio.run(ErpActionAdapter(Client()).create_plan(purchase(), "key"))


def test_plan_fields_have_erp_types_and_cannot_replace_approved_identity():
    sent = []

    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def post(self, url, body):
            sent.append(body)
            return {"id": 10, **body}

    extra = {"daily_sales": "10.25", "moq": "48.0", "lead_days": "14", "sku": "OTHER", "suggested_qty": 999}
    asyncio.run(ErpActionAdapter(Client()).create_plan(purchase(extra=extra), "key"))
    assert sent == [
        {
            "daily_sales": 10.25,
            "moq": 48,
            "lead_days": 14,
            "recommendation_no": "RPA-PLAN-key",
            "sku": "SKU-REAL",
            "suggested_qty": 72,
        }
    ]


def test_fractional_quantity_is_rejected_before_post():
    from dataclasses import replace

    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def post(self, *args):
            raise AssertionError("external request")

    with pytest.raises(AppError):
        asyncio.run(
            ErpActionAdapter(Client()).create_plan(replace(purchase(), quantity=Decimal("1.5")), "key")
        )


def test_submit_checks_order_status_and_reads_linked_approval():
    from commerce_hub.modules.execution.adapters.actions.erp import ActionReceipt

    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def post(self, url, body):
            return {"data": {"id": 20, "order_sn": "RPA-key", "status_text": "待审核"}}

        async def get(self, url, params):
            assert url == "/api/v1/approvals" and params["business_no"] == "RPA-key"
            return {"items": [{"request_no": "AP-20", "business_no": "RPA-key", "business_type": "采购单"}]}

    receipt = asyncio.run(ErpActionAdapter(Client()).submit(ActionReceipt(20, "RPA-key", "待提交")))
    assert receipt.approval_no == "AP-20" and receipt.status == "待审核"


@pytest.mark.parametrize(
    "reply",
    [{}, {"id": 20, "order_sn": "RPA-key"}, {"id": 21, "order_sn": "RPA-key", "status_text": "待审核"}],
)
def test_incomplete_submit_response_never_reports_success(reply):
    from commerce_hub.modules.execution.adapters.actions.erp import ActionReceipt

    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def post(self, url, body):
            return {"data": reply}

    with pytest.raises(AppError):
        asyncio.run(ErpActionAdapter(Client()).submit(ActionReceipt(20, "RPA-key", "待提交")))


def test_procurement_request_validates_real_date_and_strips_names():
    from pydantic import ValidationError
    from commerce_hub.entrypoints.api.routers.replenishment import ProcurementBody

    with pytest.raises(ValidationError):
        ProcurementBody(plannedArrival="2026-02-30")
    with pytest.raises(ValidationError):
        ProcurementBody(warehouseName="  ")
    assert ProcurementBody(supplierName="  供应商  ", plannedArrival="2026-11-30").model_dump(
        mode="json", exclude_none=True
    ) == {"supplierName": "供应商", "plannedArrival": "2026-11-30"}
