from copy import deepcopy

import pytest

from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.domain.product_reviews import aggregate, rule_classify, supplier_brief
from commerce_hub.modules.analysis.application.product_reviews import model_batch
from commerce_hub.modules.integrations.product_reviews import project_rows, validate_window


def review(rid, text, rating=5):
    return {"id": str(rid), "text": text, "rating": rating}


def test_high_rating_issue_and_low_rating_praise_follow_text():
    rows = [review(1, "尺码略小，建议参考胸围选择", 5), review(2, "面料柔软，通勤穿着舒适", 2)]
    result = aggregate(rows, rule_classify(rows))
    assert result["negativeReviewCount"] == 1
    assert result["issues"][0]["category"] == "SIZE_FIT"
    assert result["lowRatingCount"] == 1
    assert result["positives"][0]["category"] == "MATERIAL"


def test_one_review_multiple_topics_and_repeated_mentions_count_once():
    rows = [review(1, "尺码偏小，太紧，缝线有破损，面料柔软"), review(2, "颜色自然，剪裁利落")]
    result = aggregate(rows, rule_classify(rows))
    assert result["negativeReviewCount"] == 1
    assert {i["category"]: i["count"] for i in result["issues"]} == {"SIZE_FIT": 1, "WORKMANSHIP": 1}
    assert all(i["share"] == 0.5 for i in result["issues"])
    assert len(result["positives"]) == 2


@pytest.mark.parametrize("text", ["没有破损，尺码合适", "没有起球", "No broken zipper", "There are no loose threads"])
def test_negation_is_not_a_negative_signal(text):
    result = aggregate([review(1, text)], rule_classify([review(1, text)]))
    assert result["issues"] == []


def test_missing_rating_and_empty_text_are_unknown_not_zero():
    result = aggregate([review(1, "", None)], rule_classify([review(1, "", None)]))
    assert result["averageRating"] is None and result["unclassifiedCount"] == 1
    assert result["lowRatingCount"] == 0


@pytest.mark.parametrize("output", [
    [{"id": "wrong", "mentions": []}],
    [{"id": "1", "mentions": []}, {"id": "1", "mentions": []}],
    [{"id": "1", "mentions": [{"category": "MATERIAL", "sentiment": "NEGATIVE", "quote": "不存在的原话"}]}],
])
def test_model_output_must_cover_every_id_and_quote_original_text(output):
    with pytest.raises(HubError):
        model_batch({"envelope": {"output": {"reviews": output}}}, [review(1, "面料柔软")])


def test_duplicate_sources_deleted_and_dates_keep_correct_population():
    base = {"id": 1, "source_record_key": "r1", "store_id": 5, "listing_id": 9, "rating": "5",
            "body": "尺码偏小", "business_date": "2026/11/01", "visibility": "active"}
    rows, excluded, warnings = project_rows([
        base, {**base, "id": 2}, {**base, "id": 3, "source_record_key": "r2", "visibility": "deleted"},
        {**base, "id": 4, "source_record_key": "r3", "business_date": "2026-09-01"},
        {**base, "id": 5, "source_record_key": "r4", "business_date": None},
    ], {"erpStoreId": 5, "platform": "Amazon"}, "2026-11-01", "2026-11-17")
    assert len(rows) == 1 and rows[0]["rating"] == 5
    assert excluded == {"duplicates": 1, "deleted": 1, "outsideWindow": 1, "unknownDate": 1}
    assert warnings == []


def test_cross_store_source_is_rejected():
    with pytest.raises(HubError, match="REVIEW_SOURCE_SCOPE_DENIED"):
        project_rows([{"id": 1, "store_id": 99}], {"erpStoreId": 5, "platform": "Amazon"})


@pytest.mark.parametrize("start,end", [("2026-11-01", None), ("2026-02-30", "2026-03-01"),
                                       ("2026-11-17", "2026-11-01")])
def test_bad_date_ranges_are_rejected(start, end):
    with pytest.raises(HubError, match="REVIEW_WINDOW_INVALID"):
        validate_window(start, end)


def test_spu_only_uses_maintained_master_fields_not_sku_prefix_or_listing():
    from commerce_hub.modules.integrations.product_reviews import product_key, product_metadata
    assert product_key({"id": "r1", "sku": "SH2601-IV-M", "listingId": "9"}) == "unmapped:r1"
    assert product_metadata({"sku": "SH2601-IV-M", "name": "衬衫"}) is None
    metadata = product_metadata({"style": "SH2601", "color": "象牙白", "size": "M", "name": "衬衫 象牙白 M"})
    assert metadata["spu"] == "SH2601" and metadata["spuName"] == "衬衫"
    assert product_metadata({"spu": "SPU-1", "spu_code": "SPU-2"}) is None


def test_store_qualified_review_ids_and_exact_spu_grouping():
    from commerce_hub.modules.integrations.product_reviews import catalog
    base = {"id": 1, "source_record_key": "same", "store_id": 5, "sku": "SKU-A", "body": "尺码略小"}
    first, _, _ = project_rows([base, {**base, "id": 2}], {
        "localStoreId": "SA", "erpStoreId": 5, "platform": "Amazon", "store_name": "A"})
    second, _, _ = project_rows([{**base, "store_id": 6, "sku": "SKU-B"}], {
        "localStoreId": "SB", "erpStoreId": 6, "platform": "Shopify", "store_name": "B"})
    assert first[0]["id"] != second[0]["id"] and len(first) == 1
    for row in first + second:
        row.update(spu="SPU-1", spuName="同款", productKey="spu:SPU-1")
    value = catalog({"storeId": "SA", "storeName": "A", "reviews": first + second})[0]
    assert value["reviewCount"] == 2 and value["storeCount"] == 2
    assert value["skus"] == ["SKU-A", "SKU-B"]


def test_sampling_keeps_small_store_and_variants_visible():
    from commerce_hub.modules.domain.product_reviews import representative_reviews, scope_breakdown
    rows = [{"id": str(i), "storeId": "SA", "sku": "A", "businessDate": "2026-11-17"} for i in range(20)]
    rows += [{"id": "old", "storeId": "SB", "sku": "B", "businessDate": "2026-10-01"}]
    chosen = representative_reviews(rows, 4)
    assert len(chosen) == 4 and "old" in {r["id"] for r in chosen}
    assert len(scope_breakdown(rows, chosen)["storeBreakdown"]) == 2


def test_synthesis_rejects_invented_evidence_and_customer_suggestions():
    from commerce_hub.modules.analysis.application.product_reviews import model_synthesis
    evidence = [{"kind": "PROBLEM", "category": "SIZE_FIT", "reviewId": "r1", "quote": "尺码偏小"}]
    output = {"summary": "需要核对尺码", "findings": [{"category": "SIZE_FIT", "finding": "尺码问题",
               "evidenceIds": ["E1"]}], "customerSuggestions": [],
              "improvements": [{"category": "SIZE_FIT", "priority": "P2", "action": "核对尺码表", "owner": "商品运营",
                                "validation": "复测确认样", "evidenceIds": ["E999"]}]}
    with pytest.raises(HubError, match="REVIEW_SYNTHESIS_UNGROUNDED"):
        model_synthesis({"envelope": {"output": output}}, evidence, {"issues": [{"category": "SIZE_FIT"}]})
    output["improvements"][0]["evidenceIds"] = ["E1"]
    output["customerSuggestions"] = [{"category": "SIZE_FIT", "suggestion": "顾客要求放大尺码",
                                      "evidenceIds": ["E1"]}]
    with pytest.raises(HubError, match="REVIEW_SYNTHESIS_INCOMPLETE"):
        model_synthesis({"envelope": {"output": output}}, evidence, {"issues": [{"category": "SIZE_FIT"}]})


def test_sampling_many_variants_in_one_store_still_represents_other_stores():
    from commerce_hub.modules.domain.product_reviews import representative_reviews
    rows = [{"id": str(i), "storeId": "SA", "sku": "A" + str(i)} for i in range(300)]
    rows += [{"id": "other-shop", "storeId": "SB", "sku": "B"}]
    assert "other-shop" in {r["id"] for r in representative_reviews(rows, 4)}


def test_customer_advice_without_complaint_can_produce_improvement():
    from commerce_hub.modules.analysis.application.product_reviews import model_synthesis
    evidence = [{"kind": "CUSTOMER_SUGGESTION", "category": "COLOR_APPEARANCE", "reviewId": "r1", "quote": "希望增加绿色"}]
    output = {"summary": "顾客认可商品，希望增加颜色选择。", "findings": [],
              "customerSuggestions": [{"category": "COLOR_APPEARANCE", "suggestion": "希望增加绿色", "evidenceIds": ["E1"]}],
              "improvements": [{"category": "COLOR_APPEARANCE", "priority": "P3", "action": "与供货商评估绿色样布及打样成本",
                                "owner": "商品运营与供货商", "validation": "确认色样并收集试用意见", "evidenceIds": ["E1"]}]}
    result = model_synthesis({"envelope": {"output": output}}, evidence, {"issues": []})
    assert result["improvements"][0]["evidence"][0]["quote"] == "希望增加绿色"


def test_supplier_brief_summarizes_main_problems_without_review_sources():
    rows = [review("source-review-1", "尺码略小，建议参考胸围选择"),
            review("source-review-2", "衣物缝线有破损，需要改进质量")]
    report = {"product": {"name": "通勤衬衫", "spu": "SH2601"}, "coverage": "COMPLETE",
              "synthesisVerification": "NOT_GENERATED", **aggregate(rows, rule_classify(rows))}
    original = deepcopy(report)
    brief = supplier_brief(report)
    assert "尺码偏小" in brief and "缝线破损" in brief
    assert "复核实际尺寸与尺码表" in brief
    assert "改进方案和预计完成时间" in brief
    assert all(r["id"] not in brief and r["text"] not in brief for r in rows)
    assert all(label not in brief for label in ("评论依据", "原话：", "验证方法：", "26.9%"))
    assert report == original


def test_supplier_brief_uses_grounded_findings_and_actions():
    report = {"product": {"name": "通勤衬衫", "spu": "SH2601"}, "coverage": "COMPLETE",
              "synthesisVerification": "MODEL_GROUNDED",
              "issues": [{"category": "SIZE_FIT", "label": "尺码与版型"}],
              "findings": [{"category": "SIZE_FIT", "finding": "部分规格的胸围偏小。"}],
              "improvements": [{"category": "SIZE_FIT", "action": "建议复核胸围并完善选码说明。"}],
              "customerSuggestions": [{"category": "SIZE_FIT", "suggestion": "建议按胸围选码"},
                                      {"category": "COLOR_APPEARANCE", "suggestion": "客户希望增加绿色款。"}]}
    brief = supplier_brief(report)
    assert "胸围偏小。建议复核胸围" in brief
    assert "客户希望增加绿色款" in brief
    assert "建议按胸围选码" not in brief


def test_supplier_brief_without_problems_does_not_request_rectification():
    report = {"product": {"name": "通勤衬衫"}, "coverage": "COMPLETE", "issues": []}
    brief = supplier_brief(report)
    assert "未发现明确的集中问题" in brief
    assert "改进方案和预计完成时间" not in brief
