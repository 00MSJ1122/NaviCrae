import asyncio
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, func

from commerce_hub.bootstrap.container import Container
from commerce_hub.contracts.product_reviews import AnalysisBody
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.infrastructure.product_review_models import ProductReviewCall, ProductReviewReport
from commerce_hub.modules.analysis.application.product_reviews import ProductReviewService, MAX_REVIEWS
from commerce_hub.modules.domain.product_reviews import rule_classify
from commerce_hub.modules.integrations import product_reviews as source
from tests.integration.test_api_reports import client_for

REAL_REVALIDATE = source.revalidate_source


@pytest.fixture
def review_context(seeded, monkeypatch):
    settings = seeded.settings.model_copy(update={"operations_source_mode": "erp-readonly", "cost_cap": Decimal("0.50")})
    c = Container(settings, db=seeded.db, store=seeded.store)
    profile = {
        "approvedBy": "USER_2026-11-13", "actorId": seeded.scope.actor_id, "tenantId": seeded.scope.tenant_id,
        "environment": seeded.scope.environment, "sourceActorId": 1, "sourceTenantId": 1,
        "stores": [{"localStoreId": "SA", "erpStoreId": 5, "platform": "Amazon", "store_name": "Store A", "site": "US"}],
    }
    monkeypatch.setattr(source, "load_operations_profile", lambda: deepcopy(profile))
    async def revalidate(*args):
        source.load_capture(c, args[1], args[-1]["captureId"])
    monkeypatch.setattr("commerce_hub.modules.analysis.application.product_reviews.revalidate_source", revalidate)
    monkeypatch.setattr(source, "revalidate_source", revalidate)
    monkeypatch.setattr("commerce_hub.entrypoints.api.routers.product_reviews.revalidate_source", revalidate)

    def publish(n=3):
        reviews = []
        for i in range(n):
            text = ["面料柔软，通勤穿着舒适", "尺码略小，建议参考胸围选择", "衣物缝线有破损，需要改进质量"][i % 3]
            reviews.append({
                "id": str(i + 1), "sourceKey": str(i + 1), "sku": "0012", "listingId": "9",
                "productKey": "spu:SPU-0012", "spu": "SPU-0012", "spuName": "测试卫衣",
                "storeId": "SA", "storeName": "Store A",
                "productName": "测试卫衣", "supplierName": "供应商甲",
                "rating": 5, "text": text, "title": "", "body": text,
                "businessDate": "2026-11-17", "createdAt": "2026-11-17T01:00:00Z",
            })
        return source.store_capture(c, seeded.scope, {
            "schemaVersion": "product-reviews-spu-v2", "grouping": "SPU",
            "storeIds": ["SA"], "stores": [{"id": "SA", "name": "Store A"}], "storeId": "SA", "storeName": "Store A",
            "connectionId": "TEACHING_ERP", "mappingHash": digest(profile), "capturedAt": "2026-11-17T02:00:00Z",
            "sourceLabel": "ERP · 客服 / 商品评论", "datasetKind": "SYNTHETIC_TEACHING",
            "windowLabel": "全部已采集评论", "coverage": "COMPLETE", "warnings": [], "reviews": reviews,
        })
    return SimpleNamespace(c=c, scope=seeded.scope, publish=publish, profile=profile)


class FakeGateway:
    pricing_ref = "TEST"
    def __init__(self, failure=None):
        self.calls, self.failure = 0, failure

    def prepare_classifier(self, messages, max_tokens):
        return Decimal("0.001")

    def classifier_model_verified(self, wire):
        return True

    async def classify_json(self, messages, max_tokens):
        import json
        self.calls += 1
        if self.failure == "timeout":
            raise httpx.ReadTimeout("unknown provider outcome")
        payload = json.loads(messages[-1]["content"])
        if "reviews" in payload:
            rows = payload["reviews"]
            output = rule_classify(rows)
            for row, source_row in zip(output, rows, strict=True):
                row["suggestions"] = [{"category": "SIZE_FIT", "quote": "建议参考胸围选择"}] if "建议参考胸围选择" in source_row["text"] else []
            if self.failure == "quote":
                output[0]["mentions"] = [{"category": "MATERIAL", "sentiment": "NEGATIVE", "quote": "fabric damaged"}]
            output = {"reviews": output}
        else:
            categories = sorted({e["category"] for e in payload["evidence"] if e["kind"] == "PROBLEM"})
            suggestion_categories = sorted({e["category"] for e in payload["evidence"] if e["kind"] == "CUSTOMER_SUGGESTION"})
            def evidence(cat, kind):
                row = next(e for e in payload["evidence"] if e["category"] == cat and e["kind"] == kind)
                return [row["id"]]
            output = {"summary": "该 SPU 需要核对胸围标注与缝线牢固度，同时保留柔软面料体验。",
                      "findings": [{"category": cat, "finding": "顾客反映尺码或缝线问题。", "evidenceIds": evidence(cat, "PROBLEM")} for cat in categories],
                      "customerSuggestions": [{"category": cat, "suggestion": "顾客建议依据胸围完善选码。",
                                               "evidenceIds": evidence(cat, "CUSTOMER_SUGGESTION")} for cat in suggestion_categories],
                      "improvements": [{"category": cat, "priority": "P1", "action": "复核胸围等关键尺寸及缝线，安排改版确认样。",
                                        "owner": "供货商与商品运营", "validation": "确认样复测后再抽检下一批。",
                                        "evidenceIds": evidence(cat, "PROBLEM" if cat in categories else "CUSTOMER_SUGGESTION")}
                                       for cat in sorted(set(categories + suggestion_categories))]}
            if self.failure == "synthesis":
                output["improvements"][0]["evidenceIds"] = ["E999"]
        return {"envelope": {"output": output}, "actualModel": "TEST", "knownCost": "0.0001",
                "usage": {"inputTokens": 100, "outputTokens": 20, "cachedInputTokens": 0}}


def test_capture_paginates_only_reviews_rechecks_scope_and_keeps_high_star_text(review_context):
    x = review_context
    class Client:
        max_calls, max_seconds = 100, 120
        def __init__(self):
            self.calls, self.me_calls = 0, 0
            self.queries = []
        async def me(self):
            self.me_calls += 1
            return {"id": 1, "role": "administrator", "permissions": ["*"]}
        async def page(self, resource, query=None):
            if resource == "store-authorizations":
                return [{"id": 5, "tenant_id": 1, "platform": "Amazon", "store_name": "Store A", "site": "US"}]
            return [{"id": 7, "tenant_id": 1, "sku": "0012", "style": "SPU-0012", "name": "测试卫衣", "supplier_name": "供应商甲"}]
        async def _get(self, endpoint, query):
            self.calls += 1
            self.queries.append(query)
            assert endpoint.endswith("customer-voice") and query["kind"] == "reviews" and query["store_id"] == 5
            rows = [{"id": i, "source_record_key": str(i), "store_id": 5, "listing_id": 9, "rating": 5,
                     "sku": "0012", "body": "尺码略小", "business_date": "2026-11-17"} for i in range(1, 106)]
            return {"items": rows[query["offset"]:query["offset"]+100], "total": 105, "limit": 100, "offset": query["offset"]}
    client = Client()
    value = asyncio.run(source.capture_reviews(x.c, x.scope, "SA", client=client))
    assert len(value["reviews"]) == 105 and value["coverage"] == "COMPLETE"
    assert client.me_calls == 2 and len(client.queries) == 2
    assert source.catalog(value)[0]["name"] == "测试卫衣"


def test_real_model_uses_all_review_text_and_deterministic_counts_and_reuses_key(review_context):
    x = review_context
    x.c.settings = x.c.settings.model_copy(update={"provider_mode": "real-model"})
    gateway = FakeGateway()
    x.c.gateway = gateway
    capture = x.publish()
    service = ProductReviewService(x.c)
    body = AnalysisBody(captureId=capture["captureId"], productKey="spu:SPU-0012")
    report = asyncio.run(service.analyze(x.scope, body, "real-test"))
    assert report["verification"] == "MODEL_GROUNDED" and report["negativeReviewCount"] == 2
    assert report["reviewCount"] == 3 and report["lowRatingCount"] == 0
    assert report["synthesisVerification"] == "MODEL_GROUNDED"
    assert report["customerSuggestions"][0]["evidence"][0]["quote"] == "建议参考胸围选择"
    assert report["improvements"][0]["action"] == "复核胸围等关键尺寸及缝线，安排改版确认样。"
    assert report["issues"][0]["evidence"][0]["quote"] in report["reviews"][1]["text"]
    assert "关键尺寸" in report["supplierBrief"] and "改进方案和预计完成时间" in report["supplierBrief"]
    assert "评论依据" not in report["supplierBrief"] and "原话：" not in report["supplierBrief"]
    assert asyncio.run(service.analyze(x.scope, body, "real-test"))["id"] == report["id"]
    assert gateway.calls == 2
    with x.c.db.uow() as s:
        assert s.scalar(select(func.count()).select_from(ProductReviewCall)) == 2
        assert s.scalar(select(func.count()).select_from(ProductReviewReport)) == 1


@pytest.mark.parametrize("failure", ["quote", "timeout"])
def test_model_failures_keep_report_mark_rules_and_account_unknown(review_context, failure):
    x = review_context
    x.c.settings = x.c.settings.model_copy(update={"provider_mode": "real-model"})
    x.c.gateway = FakeGateway(failure)
    capture = x.publish()
    report = asyncio.run(ProductReviewService(x.c).analyze(
        x.scope, AnalysisBody(captureId=capture["captureId"], productKey="spu:SPU-0012"), "failed-test"
    ))
    assert report["verification"] == "RULES_ONLY" and report["negativeReviewCount"] == 2
    assert report["usage"]["realProviderSends"] == 1
    if failure == "timeout":
        assert Decimal(report["usage"]["uncertainCost"]) > 0
    assert report["ruleClassifiedCount"] == 3


def test_report_never_claims_full_population_when_sampled(review_context):
    x = review_context
    capture = x.publish(MAX_REVIEWS + 3)
    report = asyncio.run(ProductReviewService(x.c).analyze(
        x.scope, AnalysisBody(captureId=capture["captureId"], productKey="spu:SPU-0012"), "sampled"
    ))
    assert report["sampled"] and report["reviewCount"] == MAX_REVIEWS
    assert report["availableReviewCount"] == MAX_REVIEWS + 3
    assert f"分析 {MAX_REVIEWS}/{MAX_REVIEWS + 3}" in report["supplierBrief"]


def test_revoked_capture_mapping_and_cross_store_report_denied(review_context):
    x = review_context
    capture = x.publish()
    x.profile["mappingVersion"] = "changed"
    with pytest.raises(HubError, match="REVIEW_MAPPING_CHANGED"):
        source.load_capture(x.c, x.scope, capture["captureId"])
    del x.profile["mappingVersion"]
    with x.c.db.uow() as s:
        s.get(FactRecord, capture["captureId"]).revoked = True
    with pytest.raises(HubError, match="REVIEW_CAPTURE_DENIED"):
        source.load_capture(x.c, x.scope, capture["captureId"])


def test_api_requires_csrf_and_preserves_scope_and_stores_history(review_context):
    x = review_context
    capture = x.publish()
    client = client_for(x.c)
    config = client.get("/api/v1/product-reviews/config").json()
    assert config["stores"] == [{"id": "SA", "name": "Amazon · Store A"}]
    denied = client.post("/api/v1/product-reviews/captures", json={"storeId": "SX"})
    assert denied.status_code == 403
    body = {"captureId": capture["captureId"], "productKey": "spu:SPU-0012"}
    response = client.post("/api/v1/product-reviews/analyses", json=body, headers={"Idempotency-Key": "api-test"})
    assert response.status_code == 200
    report = response.json()
    assert client.get("/api/v1/product-reviews/analyses/" + report["id"]).status_code == 200
    assert client.get("/api/v1/product-reviews/analyses?storeId=SA").json()["items"][0]["id"] == report["id"]
    other = client_for(x.c, "support-b")
    assert other.get("/api/v1/product-reviews/analyses/" + report["id"]).status_code == 403
    assert other.get("/api/v1/product-reviews/captures/" + capture["captureId"]).status_code == 403
    client.headers.pop("X-CSRF-Token")
    assert client.post("/api/v1/product-reviews/analyses", json=body).status_code == 403


def test_anonymous_page_and_api_are_protected(review_context):
    raw = TestClient(create_app(review_context.c), follow_redirects=False)
    assert raw.get("/workbench/product-reviews").status_code == 303
    assert raw.get("/api/v1/product-reviews/config").status_code == 401


def test_source_revoked_during_model_call_prevents_publication(review_context, monkeypatch):
    x = review_context
    x.c.settings = x.c.settings.model_copy(update={"provider_mode": "real-model"})
    x.c.gateway = FakeGateway()
    capture = x.publish()
    validations = []

    async def validate(*args):
        validations.append(args[-1]["captureId"])
        if len(validations) == 2:
            raise HubError("ERP_SOURCE_DENIED", 403)

    monkeypatch.setattr("commerce_hub.modules.analysis.application.product_reviews.revalidate_source", validate)
    with pytest.raises(HubError, match="ERP_SOURCE_DENIED"):
        asyncio.run(ProductReviewService(x.c).analyze(
            x.scope, AnalysisBody(captureId=capture["captureId"], productKey="spu:SPU-0012"), "revoked-at-finish"
        ))
    assert len(validations) == 2 and x.c.gateway.calls == 2
    with x.c.db.uow() as s:
        row = s.scalar(select(ProductReviewReport))
        assert row.result_ref is None
        assert all(call.state == "SUCCEEDED" for call in s.scalars(select(ProductReviewCall)))


def test_history_does_not_publish_product_names_after_source_revocation(review_context, monkeypatch):
    x = review_context
    capture = x.publish()
    asyncio.run(ProductReviewService(x.c).analyze(
        x.scope, AnalysisBody(captureId=capture["captureId"], productKey="spu:SPU-0012"), "history-revoked"
    ))

    async def denied(*args):
        raise HubError("ERP_SOURCE_DENIED", 403)

    monkeypatch.setattr("commerce_hub.entrypoints.api.routers.product_reviews.revalidate_source", denied)
    response = client_for(x.c).get("/api/v1/product-reviews/analyses?storeId=SA")
    assert response.status_code == 403
    assert "测试卫衣" not in response.text


def test_synthesis_failure_preserves_classification_and_marks_reference_advice(review_context):
    x = review_context
    x.c.settings = x.c.settings.model_copy(update={"provider_mode": "real-model"})
    x.c.gateway = FakeGateway("synthesis")
    capture = x.publish()
    report = asyncio.run(ProductReviewService(x.c).analyze(x.scope, AnalysisBody(
        captureId=capture["captureId"], productKey="spu:SPU-0012"), "synthesis-failure"))
    assert report["verification"] == "MODEL_CLASSIFIED" and report["state"] == "NEEDS_REVIEW"
    assert report["synthesisVerification"] == "NOT_GENERATED"
    assert report["negativeReviewCount"] == 2 and report["modelClassifiedCount"] == 3
    assert report["usage"]["realProviderSends"] == 2
    assert "REVIEW_SYNTHESIS_UNGROUNDED" in report["warnings"]
    assert "请协助核实具体原因" in report["supplierBrief"]
    assert "尺码偏小" in report["supplierBrief"]


def two_store_context(x):
    from dataclasses import replace
    from commerce_hub.infrastructure.mysql import Actor
    with x.c.db.uow() as s:
        s.get(Actor, x.scope.actor_id).store_ids = ["SA", "SB"]
    scope = replace(x.scope, store_ids=("SA", "SB"))
    x.profile["stores"].append({"localStoreId": "SB", "erpStoreId": 6, "platform": "Shopify",
                                "store_name": "Store B", "site": "US"})
    return scope


class TwoStoreClient:
    max_calls, max_seconds = 100, 120
    def __init__(self):
        self.calls, self.store_calls = 0, []
    async def me(self):
        return {"id": 1, "role": "administrator", "permissions": ["*"]}
    async def page(self, resource, query=None):
        if resource == "store-authorizations":
            return [{"id": 5, "tenant_id": 1, "platform": "Amazon", "store_name": "Store A", "site": "US"},
                    {"id": 6, "tenant_id": 1, "platform": "Shopify", "store_name": "Store B", "site": "US"}]
        sku = query["q"]
        return [{"id": 7, "tenant_id": 1, "sku": sku, "style": "SPU-SHARED" if sku != "OTHER" else "SPU-OTHER",
                 "name": "跨店商品", "supplier_name": "供货商甲"}]
    async def _get(self, endpoint, query):
        self.calls += 1
        self.store_calls.append(query["store_id"])
        sid = query["store_id"]
        rows = [{"id": 1, "source_record_key": "same-source-id", "store_id": sid, "listing_id": sid,
                 "rating": 5, "sku": "SKU-A" if sid == 5 else "SKU-B", "body": "尺码略小，建议参考胸围选择",
                 "business_date": "2026-11-17"}]
        if sid == 6:
            rows.append({**rows[0], "id": 2, "source_record_key": "other", "sku": "OTHER"})
        return {"items": rows, "total": len(rows), "limit": 100, "offset": 0}


def test_all_stores_merge_same_spu_variants_without_cross_spu_or_id_collisions(review_context):
    x = review_context
    scope = two_store_context(x)
    client = TwoStoreClient()
    capture = asyncio.run(source.capture_reviews(x.c, scope, client=client))
    assert client.store_calls == [5, 6] and capture["storeIds"] == ["SA", "SB"]
    products = source.catalog(capture)
    assert len(products) == 2
    shared = next(p for p in products if p["spu"] == "SPU-SHARED")
    assert shared["reviewCount"] == 2 and shared["storeCount"] == 2
    assert shared["skus"] == ["SKU-A", "SKU-B"]
    assert len({r["id"] for r in capture["reviews"]}) == 3
    report = asyncio.run(ProductReviewService(x.c).analyze(scope, AnalysisBody(
        captureId=capture["captureId"], productKey=shared["key"]), "cross-store-spu"))
    assert report["reviewCount"] == 2 and len(report["storeBreakdown"]) == 2
    assert all(r["sku"] != "OTHER" for r in report["reviews"])
    assert "SPU：SPU-SHARED" in report["supplierBrief"]


def test_second_contributing_store_scope_required_for_capture_and_report_reads(review_context):
    from dataclasses import replace
    x = review_context
    scope = two_store_context(x)
    capture = asyncio.run(source.capture_reviews(x.c, scope, client=TwoStoreClient()))
    service = ProductReviewService(x.c)
    report = asyncio.run(service.analyze(scope, AnalysisBody(
        captureId=capture["captureId"], productKey="spu:SPU-SHARED"), "scope-both"))
    narrow = replace(scope, store_ids=("SA",))
    with pytest.raises(HubError, match="REVIEW_CAPTURE_DENIED"):
        source.load_capture(x.c, narrow, capture["captureId"])
    with pytest.raises(HubError, match="REVIEW_REPORT_DENIED"):
        asyncio.run(service.result(narrow, report["id"]))


def test_source_revalidation_checks_every_contributing_store(review_context, monkeypatch):
    from commerce_hub.modules.integrations.adapters.teaching_erp.operations import authorize_profile
    x = review_context
    scope = two_store_context(x)
    capture = asyncio.run(source.capture_reviews(x.c, scope, client=TwoStoreClient()))
    class Restricted(TwoStoreClient):
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def page(self, resource, query=None):
            return (await super().page(resource, query))[:1] if resource == "store-authorizations" else []
    monkeypatch.setattr(source, "ReviewClient", lambda *args: Restricted())
    # Call the module's real function saved before fixture patching.
    with pytest.raises(HubError, match="OPERATIONS_MAPPING_DENIED"):
        asyncio.run(REAL_REVALIDATE(x.c, scope, capture))
    with pytest.raises(HubError):
        authorize_profile(x.profile, scope.to_wire(), {"id": 1, "role": "administrator", "permissions": ["*"]}, [], "SB")


def test_new_analysis_rejects_legacy_listing_grouping(review_context):
    x = review_context
    capture = x.publish()
    with pytest.raises(HubError, match="REVIEW_SPU_REQUIRED"):
        asyncio.run(ProductReviewService(x.c).analyze(x.scope, AnalysisBody(
            captureId=capture["captureId"], productKey="listing:9"), "legacy-group"))


def test_entire_classify_and_synthesize_cost_reserved_before_sending(review_context):
    x = review_context
    x.c.settings = x.c.settings.model_copy(update={"provider_mode": "real-model"})
    class Expensive(FakeGateway):
        def prepare_classifier(self, messages, max_tokens):
            return Decimal("0.30")
    x.c.gateway = Expensive()
    capture = x.publish()
    report = asyncio.run(ProductReviewService(x.c).analyze(x.scope, AnalysisBody(
        captureId=capture["captureId"], productKey="spu:SPU-0012"), "reserve-all-stages"))
    assert x.c.gateway.calls == 0 and report["usage"]["realProviderSends"] == 0
    assert "REVIEW_BUDGET_EXCEEDED" in report["warnings"]
    assert report["verification"] == "RULES_ONLY"


def test_admin_only_role_can_analyze_and_view_workspace_report_with_scope_checks(review_context):
    from commerce_hub.infrastructure.mysql import Actor
    from dataclasses import replace

    x = review_context
    capture = x.publish()
    with x.c.db.uow() as session:
        session.get(Actor, x.scope.actor_id).roles = ["ADMIN"]
    client = client_for(x.c)
    response = client.post("/api/v1/product-reviews/analyses", headers={"Idempotency-Key": "admin-review"},
        json={"captureId": capture["captureId"], "productKey": "spu:SPU-0012"})
    assert response.status_code == 200, response.text
    report = response.json()
    with x.c.db.uow() as session:
        owner = session.get(Actor, "DEMO_APPROVER")
        session.get(ProductReviewReport, report["id"]).actor_id = owner.id
    assert client.get("/api/v1/product-reviews/analyses/" + report["id"]).status_code == 200
    assert client.get("/api/v1/product-reviews/analyses").json()["items"][0]["id"] == report["id"]
    service = ProductReviewService(x.c)
    with x.c.db.uow() as session:
        with pytest.raises(HubError, match="REVIEW_REPORT_DENIED"):
            service.authorize(session, replace(x.scope, store_ids=()), report["id"])
    with x.c.db.uow() as session:
        session.get(Actor, x.scope.actor_id).roles = ["ANALYST", "EXECUTOR"]
    assert client.get("/api/v1/product-reviews/analyses/" + report["id"]).status_code == 403


def test_existing_report_rebuilds_supplier_brief_without_rewriting_evidence(review_context):
    import json
    from commerce_hub.infrastructure.artifacts import ArtifactRef

    x = review_context
    capture = x.publish()
    service = ProductReviewService(x.c)
    report = asyncio.run(service.analyze(x.scope, AnalysisBody(
        captureId=capture["captureId"], productKey="spu:SPU-0012"), "existing-supplier-brief"))
    report["supplierBrief"] = '旧稿：评论依据：[review-2]「尺码略小」'
    service.finish(x.scope, report)
    with x.c.db.uow() as session:
        row = session.get(ProductReviewReport, report["id"])
        ref = ArtifactRef(row.result_ref, row.result_hash)
        calls_before = session.scalar(select(func.count()).select_from(ProductReviewCall))
    result = asyncio.run(service.result(x.scope, report["id"]))
    assert "尺码偏小" in result["supplierBrief"] and "缝线破损" in result["supplierBrief"]
    assert "评论依据" not in result["supplierBrief"] and "review-2" not in result["supplierBrief"]
    assert {k: v for k, v in result.items() if k != "supplierBrief"} == {
        k: v for k, v in report.items() if k != "supplierBrief"}
    assert json.loads(x.c.store.read(ref))["supplierBrief"] == report["supplierBrief"]
    with x.c.db.uow() as session:
        assert session.scalar(select(func.count()).select_from(ProductReviewCall)) == calls_before
