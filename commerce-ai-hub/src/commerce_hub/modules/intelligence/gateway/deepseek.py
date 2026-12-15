from decimal import Decimal
from commerce_hub.modules.intelligence.gateway.chat_json import ChatJsonGateway
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.clock import digest


class DeepSeekGateway(ChatJsonGateway):
    """Approved existing DeepSeek route; the transport stays behind the durable ledger."""

    def __init__(self, settings, client=None):
        super().__init__(settings, client)
        self.fingerprint = digest(
            {
                "base": self.fingerprint,
                "adapter": "deepseek-json-thinking-disabled-v1",
                "currency": settings.billing_currency,
                "cachedInputPrice": str(settings.model_cached_input_price),
            }
        )
        self.receipt_path = "preflight/" + self.fingerprint + "/receipt.json"

    def _configuration(self):
        super()._configuration()
        s = self.settings
        if s.model_base_url.rstrip("/") != "https://stariver.top/v1":
            raise HubError("MODEL_ROUTE_NOT_APPROVED", 409)
        if s.model_id != "deepseek-v4-flash" or s.billing_currency != "CNY":
            raise HubError("MODEL_PRICING_NOT_APPROVED", 409)
        if (
            s.pricing_ref != "stariver-v4-flash-cny-user-2026-11-12"
            or s.model_input_price != Decimal("1.632")
            or s.model_output_price != Decimal("6.528")
            or s.model_cached_input_price != Decimal("0.03264")
        ):
            raise HubError("MODEL_PRICING_NOT_APPROVED", 409)

    def classifier_model_verified(self, wire):
        return wire.get("actualModel") in {"deepseek-v4-flash", "deepseek-flash"}

    def _body(self, messages, max_tokens):
        body = super()._body(messages, max_tokens)
        body["thinking"] = {"type": "disabled"}
        return body

    async def _send(self, messages, max_tokens):
        value = await super()._send(messages, max_tokens)
        if value.get("actualModel") not in {"deepseek-v4-flash", "deepseek-flash"}:
            raise HubError("MODEL_IDENTITY_UNVERIFIED", 409)
        value["currency"] = "CNY"
        return value
