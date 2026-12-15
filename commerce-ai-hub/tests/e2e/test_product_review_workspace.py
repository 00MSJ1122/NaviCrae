from copy import deepcopy
from urllib.parse import urlsplit

from playwright.sync_api import expect
from commerce_hub.modules.domain.product_reviews import aggregate, rule_classify, supplier_brief
from tests.e2e.test_workspace_modules import login


def test_review_list_loads_automatically_and_analyzes_each_spu_in_dialog(web_app, browser, tmp_path):
    _, base = web_app
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
    context.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => {window.copiedSupplierBrief = text;}}});")
    page = context.new_page()
    errors, captures, analyses = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    reviews = [{
        "id": str(i), "text": ["尺码略小，建议参考胸围选择", "衣物缝线有破损，需要改进质量",
                              "面料柔软，通勤穿着舒适"][i % 3],
        "rating": 5, "businessDate": "2026-11-17", "storeId": "SA" if i % 2 else "SB",
        "storeName": "授权店铺" if i % 2 else "第二店铺", "sku": "SH2601-IV-S" if i % 2 else "SH2601-NV-M",
    } for i in range(1, 24)]
    product = {"key": "spu:SH2601", "spu": "SH2601", "name": "棉质通勤衬衫", "sku": "SH2601-IV-S",
               "skus": ["SH2601-IV-S", "SH2601-NV-M"], "storeCount": 2,
               "listingId": "482", "supplierName": "供应商甲", "reviewCount": 23, "averageRating": 5}
    report = {
        "id": "R" * 26, "state": "SUCCEEDED", "verification": "MODEL_GROUNDED", "captureId": "C" * 26,
        "product": product, "storeIds": ["SA", "SB"], "storeId": "SA", "storeName": "授权店铺", "windowLabel": "全部已采集评论",
        "capturedAt": "2026-11-17T02:00:00Z", "coverage": "COMPLETE", "datasetKind": "USER_MAINTAINED",
        "sampled": False, "availableReviewCount": 23, "warnings": [], **aggregate(reviews, rule_classify(reviews)),
    }
    report.update(synthesisVerification="MODEL_GROUNDED", statisticsSummary=report["summary"],
                  storeBreakdown=[{"storeId": "SA", "storeName": "授权店铺", "availableReviewCount": 12, "analyzedReviewCount": 12},
                                  {"storeId": "SB", "storeName": "第二店铺", "availableReviewCount": 11, "analyzedReviewCount": 11}],
                  customerSuggestions=[{"category": "SIZE_FIT", "suggestion": "顾客建议完善胸围选码指引",
                                        "evidence": [{"reviewId": "3", "quote": "建议参考胸围选择"}]}],
                  improvements=[{"category": "WORKMANSHIP", "priority": "P1", "action": "与供货商复核缝线破损并确认改进样",
                                 "owner": "供货商与商品运营", "validation": "对改进样做缝线复检",
                                 "evidence": [{"reviewId": "1", "quote": "衣物缝线有破损，需要改进质量"}]}])
    report["supplierBrief"] = supplier_brief(report)

    products = [product, {**product, "key": "spu:TEE2602", "spu": "TEE2602", "name": "透气棉质T恤", "reviewCount": 8, "sku": "TEE2602-R-S", "skus": ["TEE2602-R-S"]},
                *[{**product, "key": f"spu:OTHER{i}", "spu": f"OTHER{i}", "name": f"其他商品{i}", "sku": f"OTHER{i}-S", "skus": [f"OTHER{i}-S"]} for i in range(11)],
                {**product, "key": "unmapped:r1", "spu": None, "name": "SPU 待维护商品", "sku": "NO-SPU", "skus": ["NO-SPU"]}]
    deferred_analyses = []

    def next_analysis():
        for _ in range(100):
            if deferred_analyses:
                return deferred_analyses.pop()
            page.wait_for_timeout(20)
        raise AssertionError('Analysis request did not reach the API')

    def intercept(route):
        request = route.request
        endpoint = urlsplit(request.url).path
        if endpoint.endswith("/config"):
            data = {"stores": [{"id": "SA", "name": "授权店铺"}, {"id": "SB", "name": "第二店铺"}], "sourceMode": "erp-readonly",
                    "providerMode": "real-model", "maxReviews": 240, "categories": [
                        {"id": "SIZE_FIT", "label": "尺码与版型"}, {"id": "WORKMANSHIP", "label": "做工与耐用性"}]}
        elif endpoint.endswith("/snapshot"):
            data = {"captureRequired": True}
        elif endpoint.endswith("/captures"):
            captures.append(request.post_data_json)
            data = {"captureId": "C" * 26, "products": products, "totalReviews": 23,
                    "coverage": "COMPLETE", "warnings": [], "stores": [{"id": "SA"}, {"id": "SB"}], "capturedAt": report["capturedAt"],
                    "windowLabel": "全部已采集评论"}
        elif endpoint.endswith("/analyses") and request.method == "POST":
            assert request.headers.get("idempotency-key")
            analyses.append(request.post_data_json)
            deferred_analyses.append(route)
            return
        else:
            raise AssertionError(f"Unexpected review request: {request.method} {endpoint}")
        route.fulfill(status=200, json=deepcopy(data))

    page.route("**/api/v1/product-reviews/**", intercept)
    login(page, base)
    assert captures == []
    page.locator(".hub-nav").get_by_role("link", name="商品评论分析", exact=True).click()
    expect(page.locator('#reviews-products tr')).to_have_count(10)
    expect(page.locator('#reviews-product-count')).to_contain_text('13 个 SPU')
    expect(page.locator('#reviews-product-pager')).to_contain_text('共 14 条')
    expect(page.locator('#reviews-products tr').first).to_contain_text('SH2601')
    assert captures == [{"storeIds": ["SA", "SB"], "dateFrom": None, "dateTo": None}]
    assert analyses == []
    expect(page.locator('#reviews-capture-form, #reviews-store, #reviews-window, #reviews-selected')).to_have_count(0)
    expect(page.locator('#reviews-analysis-dialog')).not_to_be_visible()
    page.locator('#reviews-product-pager').get_by_role('button', name='下一页').click()
    expect(page.locator('#reviews-products tr')).to_have_count(4)
    expect(page.get_by_role('button', name='分析 SPU 待维护商品 的评论')).to_be_disabled()
    page.locator('#reviews-product-search').fill('SH2601')
    expect(page.locator('#reviews-products tr')).to_have_count(1)
    expect(page.locator('#reviews-product-pager')).to_contain_text('第 1 / 1 页')
    page.get_by_role('button', name='分析 SH2601 的评论').click()
    expect(page.locator('#reviews-analysis-dialog')).to_be_visible()
    expect(page.locator('#reviews-analysis-progress')).to_be_visible()
    expect(page.locator('#reviews-product-name')).to_contain_text('SH2601')
    expect(page.locator('#reviews-report')).to_be_hidden()
    assert analyses == [{"captureId": "C" * 26, "productKey": "spu:SH2601"}]
    next_analysis().fulfill(status=200, json=deepcopy(report))
    expect(page.locator('#reviews-analysis-progress')).to_be_hidden()
    expect(page.locator("#reviews-summary")).to_contain_text("23 条评论")
    expect(page.locator("#reviews-verification")).to_contain_text("引文已核验")
    expect(page.locator("#reviews-coverage")).to_contain_text("第二店铺")
    expect(page.locator("#reviews-customer-suggestions")).to_contain_text("顾客建议完善胸围选码指引")
    expect(page.locator("#reviews-improvements")).to_contain_text("复核缝线破损")
    page.locator("#reviews-issues details summary").first.click()
    expect(page.locator("#reviews-issues blockquote").first).to_be_visible()
    brief = page.locator("#reviews-brief").input_value()
    assert "缝线" in brief and "您好" in brief
    assert all(label not in brief for label in ("评论依据", "原话：", "依据：", "[1]", "[3]"))
    page.locator("#reviews-copy").click()
    expect(page.locator("#reviews-copy-status")).to_contain_text("已复制沟通稿")
    assert page.evaluate("window.copiedSupplierBrief") == brief
    expect(page.locator("#reviews-report > section > .module-card-heading > h2")).to_have_text([
        "商品问题总结", "商品改进清单", "主要问题与评论依据", "顾客提出的建议", "供货商沟通稿",
    ])
    expect(page.get_by_role("heading", name="评论明细", exact=True)).to_have_count(0)
    expect(page.locator("#reviews-details, #reviews-category, #reviews-sentiment, #reviews-detail-pager")).to_have_count(0)
    page.locator("#reviews-improvements details summary").first.click()
    expect(page.locator("#reviews-improvements blockquote").first).to_be_visible()
    expect(page.locator("#reviews-improvements blockquote small").first).to_contain_text("授权店铺 · SH2601-IV-S")
    with page.expect_download() as info:
        page.locator("#reviews-download").click()
    downloaded = tmp_path / "supplier.txt"
    info.value.save_as(downloaded)
    assert downloaded.read_text("utf8") == brief
    for width in (760, 1280, 1440, 1920):
        page.set_viewport_size({"width": width, "height": 1000})
        if width >= 1280:
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        box = page.locator('#reviews-analysis-dialog').bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= width
    page.screenshot(path=str(tmp_path / "product-review-dialog.png"), full_page=True)
    page.locator('#reviews-dialog-close').click()
    expect(page.locator('#reviews-analysis-dialog')).not_to_be_visible()
    expect(page.get_by_role('button', name='分析 SH2601 的评论')).to_be_focused()
    page.get_by_role('button', name='分析 SH2601 的评论').click()
    expect(page.locator('#reviews-summary')).to_be_visible()
    assert len(analyses) == 1
    page.keyboard.press('Escape')
    expect(page.locator('#reviews-analysis-dialog')).not_to_be_visible()
    page.locator(".hub-nav").get_by_role("link", name="业务知识库", exact=True).click()
    page.locator(".hub-nav").get_by_role("link", name="商品评论分析", exact=True).click()
    expect(page.locator('#reviews-products tr')).to_have_count(1)
    assert len(captures) == 1
    page.locator('#reviews-product-search').fill('TEE2602')
    with page.expect_request('**/api/v1/product-reviews/analyses'):
        page.get_by_role('button', name='分析 TEE2602 的评论').click()
    expect(page.locator('#reviews-analysis-progress')).to_be_visible()
    expect(page.locator('#reviews-summary')).to_be_hidden()
    assert analyses[-1]['productKey'] == 'spu:TEE2602'
    second_report = {**deepcopy(report), 'product': products[1], 'summary': 'T恤的独立分析结果'}
    next_analysis().fulfill(status=200, json=second_report)
    expect(page.locator('#reviews-summary')).to_have_text('T恤的独立分析结果')
    page.keyboard.press('Escape')
    page.locator('#reviews-refresh').click()
    expect(page.locator('#reviews-refresh')).to_be_enabled()
    assert len(captures) == 2
    expect(page.locator('#reviews-products')).not_to_contain_text('已分析')
    with page.expect_request('**/api/v1/product-reviews/analyses'):
        page.get_by_role('button', name='分析 TEE2602 的评论').click()
    expect(page.locator('#reviews-analysis-progress')).to_be_visible()
    assert len(deferred_analyses) == 1
    next_analysis().fulfill(status=429, json={'error': {'code': 'REVIEW_RATE_LIMIT'}})
    expect(page.locator('#reviews-analysis-error')).to_contain_text('短时间分析次数较多')
    expect(page.locator('#reviews-analysis-retry')).to_be_enabled()
    with page.expect_request('**/api/v1/product-reviews/analyses'):
        page.locator('#reviews-analysis-retry').click()
    next_analysis().fulfill(status=200, json=deepcopy(second_report))
    expect(page.locator('#reviews-summary')).to_have_text('T恤的独立分析结果')
    expect(page.locator('#reviews-analysis-error')).to_be_hidden()
    page.evaluate("window.hubWorkspace.navigate('/workbench/knowledge')")
    expect(page.locator('#reviews-analysis-dialog')).not_to_be_visible()
    page.evaluate("window.hubWorkspace.navigate('/workbench/product-reviews')")
    page.evaluate("window.dispatchEvent(new Event('hub-session-invalid'))")
    expect(page.locator('#reviews-products')).to_contain_text('请登录后查看商品评论')
    expect(page.locator('#reviews-report')).to_be_hidden()
    expect(page.locator('#reviews-brief')).to_have_value('')
    assert errors == []
    context.close()


def test_review_list_empty_failure_retry_and_direct_entry(web_app, browser):
    _, base = web_app
    context = browser.new_context()
    page = context.new_page()
    failures, captures = [], []

    def intercept(route):
        endpoint = urlsplit(route.request.url).path
        if endpoint.endswith('/config'):
            data = {'stores': [{'id': 'SA', 'name': '授权店铺'}], 'categories': []}
        elif endpoint.endswith('/snapshot'):
            data = {'captureRequired': True}
        elif endpoint.endswith('/captures'):
            captures.append(route.request.post_data_json)
            if len(captures) == 1:
                route.fulfill(status=503, json={'error': {'code': 'ERP_TRANSPORT_UNAVAILABLE'}})
                return
            data = {'captureId': 'C' * 26, 'products': [], 'totalReviews': 0, 'stores': [{'id': 'SA'}],
                    'capturedAt': '2026-11-17T02:00:00Z', 'coverage': 'COMPLETE', 'warnings': []}
        else:
            raise AssertionError(endpoint)
        route.fulfill(status=200, json=data)

    page.on('pageerror', lambda error: failures.append(str(error)))
    page.route('**/api/v1/product-reviews/**', intercept)
    login(page, base)
    page.goto(base + '/workbench/product-reviews')
    expect(page.locator('#reviews-error')).to_contain_text('暂时无法连接 ERP')
    expect(page.locator('#reviews-refresh')).to_be_enabled()
    page.locator('#reviews-refresh').click()
    expect(page.locator('#reviews-products')).to_contain_text('当前授权店铺暂无商品评论')
    expect(page.locator('#reviews-product-count')).to_have_text('0 个 SPU')
    expect(page.locator('#reviews-error')).to_be_hidden()
    assert len(captures) == 2 and failures == []
    context.close()
