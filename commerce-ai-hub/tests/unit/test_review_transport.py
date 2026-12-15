import asyncio
from types import SimpleNamespace
import httpx
import pytest
from pydantic import ValidationError
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.bootstrap.replenishment_settings import Settings as ERPOptions
from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
from commerce_hub.modules.execution.adapters.actions.erp import ErpActionAdapter
from commerce_hub.foundation.replenishment_errors import ErpError


def test_new_profile_defaults_to_cloud_and_cny(monkeypatch):
    monkeypatch.delenv("MVP_PROVIDER_MODE", raising=False)
    monkeypatch.delenv("BILLING_CURRENCY", raising=False)
    value = Settings(_env_file=None)
    assert value.provider_mode == "real-model" and value.billing_currency == "CNY"


def test_erp_certificate_verification_cannot_be_disabled():
    assert ERPOptions().ERP_TLS_VERIFY is True
    with pytest.raises(ValidationError):
        ERPOptions(ERP_TLS_VERIFY=False)


def test_erp_uncertain_post_is_not_retried():
    sends = []

    def respond(req):
        if str(req.url).endswith("access-token"):
            return httpx.Response(200, json={"data": {"access_token": "synthetic", "expires_in": 7200}})
        sends.append(req.url.path)
        raise httpx.ReadTimeout("response lost", request=req)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with pytest.raises(ErpError):
                await ErpClient(ERPOptions(), client).post("/api/v1/workflows/purchase-orders/88/submit", {})

    asyncio.run(run())
    assert len(sends) == 1


def test_erp_reconcile_exactly_matches_order_and_distinguishes_draft():
    class Client:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def get(self, path, params=None):
            return {
                "items": [
                    {"id": 1, "order_sn": "OTHER", "status_text": "待审核"},
                    {"id": 88, "order_sn": "RPA-target-v1", "status_text": "待提交"},
                ]
            }

    value = asyncio.run(ErpActionAdapter(Client()).reconcile("target-v1"))
    assert value["po_id"] == 88 and value["state"] == "DRAFT"


def test_erp_reconcile_rejects_ambiguous_identity():
    class Client:
        async def get(self, path, params=None):
            return {"items": [{"id": 1, "order_sn": "RPA-target"}, {"id": 2, "order_sn": "RPA-target"}]}

    with pytest.raises(Exception) as error:
        asyncio.run(ErpActionAdapter(Client()).reconcile("target"))
    assert getattr(error.value, "code", None) == "ERP_IDENTITY_AMBIGUOUS"
