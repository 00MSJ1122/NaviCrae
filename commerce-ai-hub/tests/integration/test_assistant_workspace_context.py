"""Regression coverage for natural product / order context in the merged assistant."""
import asyncio

import pytest

from commerce_hub.bootstrap.container import Container
from commerce_hub.contracts.assistant import AssistantSlots
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.assistant.context import resolve_catalog, erp_policy_request
from commerce_hub.modules.assistant.classifier import classify_rules
from tests.integration.test_api_reports import client_for
from tests.integration.test_assistant_api import post


@pytest.mark.parametrize("question", ["TEE-R-M 还有多少库存？", "Tee red M 库存多少？"])
def test_literal_sku_and_product_variant_use_latest_captured_window(seeded, question):
    c = Container(seeded.settings, seeded.db, seeded.store)
    response = post(client_for(c), question).json()
    assert response["status"] == "ANSWERED"
    assert response["slots"]["sku"] == "TEE-R-M"
    assert (response["slots"]["dateFrom"], response["slots"]["dateTo"]) == ("2026-11-01", "2026-11-10")
    assert response["slots"]["sources"]["period"] == "LATEST_CAPTURED_SALES_WINDOW"
    assert response["usage"]["realProviderSends"] == 0


def test_ambiguous_product_asks_for_variant_once_then_resolves(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    question = "Tee 库存多少"
    first = post(client, question).json()
    assert first["status"] == "NEEDS_INPUT"
    assert set(first["clarification"]["options"]) == {"TEE-R-M", "TEE-R-L", "TEE-B-M"}
    assert all(p["productName"] == "Tee" for p in first["facts"]["productCandidates"])
    chosen = post(client, question, "chosen-product", continuationToken=first["clarification"]["continuationToken"], clarificationAnswer="TEE-R-L").json()
    assert chosen["status"] == "ANSWERED"
    assert chosen["slots"]["sku"] == "TEE-R-L"
    assert {r["sku"] for r in chosen["facts"]["rows"]} == {"TEE-R-L"}


def test_product_care_resolves_catalog_without_inventing_material(seeded):
    c = Container(seeded.settings.model_copy(update={"source_mode": "erp-readonly"}), seeded.db, seeded.store)
    response = post(client_for(c), "Tee red M 怎么洗？").json()
    assert response["route"] == "PRODUCT_FAQ"
    assert response["slots"]["sku"] == "TEE-R-M"
    assert response["status"] == "NO_EVIDENCE"
    assert response["analysisId"] is None
    assert not response["evidence"]


def test_catalog_identification_preserves_current_erp_access_check(seeded, monkeypatch):
    from tests.integration.test_inventory_api import erp_snapshot

    c, scope, _, _, allowed = erp_snapshot(seeded, monkeypatch)
    allowed.remove(2)
    with pytest.raises(HubError) as denied:
        asyncio.run(resolve_catalog(c, scope, AssistantSlots(store_id="SA"), "Tee red M 库存"))
    assert denied.value.status == 403


def test_return_uses_exact_captured_order_context(seeded, monkeypatch):
    from commerce_hub.modules.integrations.adapters.teaching_erp.pull import collect, publish
    from commerce_hub.modules.integrations import source_config
    from tests.integration.test_erp_capture import FakeSource
    from tests.integration.test_erp_mapping import profile

    class Source(FakeSource):
        async def detail(self, resource, identifier):
            value = await super().detail(resource, identifier)
            value.update({"country": "US"} if resource == "sales-orders" else {"category": "apparel"})
            return value

    data = asyncio.run(collect(Source(), profile(), seeded.scope.to_wire(), "ORD-1"))
    publish(seeded.db, seeded.store, seeded.scope, data)
    c = Container(seeded.settings.model_copy(update={"source_mode": "erp-readonly"}), seeded.db, seeded.store)
    monkeypatch.setattr(source_config, "load_profile", lambda _: profile())
    classification = classify_rules("ORD-1 可以退货吗")
    classification.slots.store_id = "SA"
    from sqlalchemy import select
    from commerce_hub.infrastructure.mysql import FactRecord
    with c.db.uow() as session:
        facts = list(session.scalars(select(FactRecord).where(FactRecord.source_system == "TEACHING_ERP")))
    info = source_config.describe_source(c, seeded.scope, facts, {"parameters": {}})
    assert len(info["captures"]) == 1, info
    assert info["captures"][0]["orderNumber"] == "ORD-1"
    request = erp_policy_request(c, seeded.scope, classification, "ORD-1 可以退货吗")
    assert request is not None
    assert request["parameters"]["subjectOrderId"] == data["sourceId"]
    assert classification.slots.order_number == "ORD-1"
    assert request["parameters"]["marketplace"] == data["order"]["platform"]
    assert request["parameters"]["jurisdictionCountry"] == data["order"]["country"]
    assert request["asOf"] == data["captureCompletedAt"]
    other = classify_rules("ORD-10 可以退货吗")
    other.slots.store_id = "SA"
    assert erp_policy_request(c, seeded.scope, other, "ORD-10 可以退货吗") is None


def test_assistant_rechecks_manual_completion_before_reusing_cached_answer(seeded):
    from commerce_hub.modules.integrations.inventory import fixture_bundle, bundle_version
    from commerce_hub.modules.integrations.scoped_replenishment import scoped_row
    from commerce_hub.modules.integrations.data_completion import save_completion

    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    question = 'TEE-R-L 库存多少'
    first = post(client, question).json()
    assert first['facts']['rows'][0]['unitCost'] is None
    bundle = fixture_bundle(seeded.scope, ['SA'])
    context = {'storeId': 'SA', 'warehouseId': 'W1', 'dateFrom': '2026-11-01', 'dateTo': '2026-11-10', 'safetyDays': 7}
    row = scoped_row(bundle, context, 'TEE-R-L')
    save_completion(c, seeded.scope, bundle, bundle_version(bundle, []), row, {'unitCost': '0'}, '核对零价样品')
    stale = post(client, question)
    assert stale.status_code == 409
    current = post(client, question, 'after-completion').json()
    assert current['facts']['rows'][0]['unitCost'] == '0'


def test_product_question_uses_current_erp_catalog_with_legacy_fixture_form(seeded, monkeypatch):
    from tests.integration.test_inventory_api import erp_snapshot

    c, _, _, _, _ = erp_snapshot(seeded, monkeypatch)
    response = post(client_for(c), 'Tee red M 怎么洗？', storeId='SA').json()
    assert response['route'] == 'PRODUCT_FAQ'
    assert response['slots']['sku'] == 'TEE-R-M'
    assert response['status'] == 'NO_EVIDENCE'
    assert response['facts']['internalDocuments'] is True
    assert response['analysisId'] is None
