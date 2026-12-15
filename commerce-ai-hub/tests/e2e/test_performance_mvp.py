from pathlib import Path
import pytest
from playwright.sync_api import expect
from tests.e2e.test_workspace_modules import login

@pytest.fixture()
def performance_web_app(seeded, request):
    seeded.settings = seeded.settings.model_copy(update={"performance_source_mode": "fixture"})
    return request.getfixturevalue("web_app")

@pytest.mark.parametrize("kind,expected", [("finance", "50.00"), ("advertising", "2.5%")])
def test_report_in_original_workspace(browser, performance_web_app, kind, expected):
    c, base = performance_web_app
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors, writes = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    login(page, base)
    page.goto(base + "/workbench/" + kind)
    root = page.locator('[data-performance="'+kind+'"]')
    expect(root.locator('select[name="storeId"] option')).to_have_count(1)
    root.locator('[name="dateFrom"]').fill("2026-11-10")
    root.locator('[name="dateTo"]').fill("2026-11-11")
    root.locator('[data-capture]').click()
    expect(root.locator('[data-query-status]')).to_contain_text("数据已冻结", timeout=20000)
    root.locator('[data-report]').click()
    expect(root.locator('[data-result-status]')).to_contain_text("SUCCEEDED", timeout=30000)
    expect(root.locator('[data-result-status]')).to_contain_text("模型发送 0 次")
    expect(root.locator('[data-kpis]')).to_contain_text(expected)
    aid = page.url.split("analysisId=")[1]
    raw = page.request.get(base+'/api/v1/'+kind+'/analyses/'+aid+'/result')
    exported = page.request.get(base+'/api/v1/'+kind+'/analyses/'+aid+'/export')
    assert raw.body() == exported.body() and raw.headers['x-result-hash'] == exported.headers['x-result-hash']
    root.locator('[data-evidence] button').first.click()
    expect(root.locator('[data-evidence-dialog]')).to_be_visible()
    root.locator('[data-close-evidence]').click()
    output = Path(__file__).parents[2] / "docs/delivery/screenshots"
    output.mkdir(parents=True, exist_ok=True)
    page.evaluate("document.activeElement.blur(); window.scrollTo(0, 0)")
    page.screenshot(path=str(output/(kind+'-desktop.png')), full_page=True)
    root.locator('[name="question"]').fill('补充诊断问题')
    root.locator('[name="question"]').blur()
    expect(root.locator('[data-report]')).to_be_enabled()
    original_summary = root.locator('[data-source-summary]').inner_text()
    root.locator('[name="dateTo"]').fill('2026-11-12')
    expect(root.locator('[data-query-status]')).to_contain_text('仍是原报告')
    expect(root.locator('[data-kpis]')).to_contain_text(expected)
    assert root.locator('[data-source-summary]').inner_text() == original_summary
    expect(root.locator('[data-report]')).to_be_disabled()
    page.reload()
    expect(root.locator('[data-result-status]')).to_contain_text("SUCCEEDED", timeout=20000)
    other = 'advertising' if kind == 'finance' else 'finance'
    page.locator('a[data-nav="'+other+'"]').click()
    expect(page.locator('[data-performance="'+other+'"]')).to_be_visible()
    page.go_back()
    expect(root).to_be_visible()
    expect(root.locator('[data-result-status]')).to_contain_text("SUCCEEDED", timeout=20000)
    for width in (900, 390):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), page.evaluate("Array.from(document.querySelectorAll('body *')).filter(e=>e.getBoundingClientRect().right>innerWidth+1 && e.offsetWidth).slice(0,12).map(e=>({tag:e.tagName,cls:e.className,width:e.getBoundingClientRect().width,right:e.getBoundingClientRect().right}))")
    if page.locator('#assistant-panel').is_visible():
        page.locator('#assistant-close').click()
    page.locator('#assistant-launcher').click()
    panel_bounds = page.locator('#assistant-panel').bounding_box()
    assert panel_bounds['x'] >= 0 and panel_bounds['x'] + panel_bounds['width'] <= 390
    page.locator('#assistant-close').click()
    page.evaluate("document.activeElement.blur(); window.scrollTo(0, 0)")
    page.screenshot(path=str(output/(kind+'-mobile.png')), full_page=True)
    report_count = len([u for u in writes if u.endswith('/'+kind+'/analyses')])
    assert report_count == 1
    assert not errors, errors
    page.close()


@pytest.mark.parametrize("case,kind,expected", [
    ("missing_fee", "finance", "55.00"),
    ("missing_ads", "finance", "50.00"),
    ("zero_clicks", "advertising", "0%"),
    ("immature", "advertising", "100.00"),
])
def test_boundary_reports_render_real_backend(browser, performance_web_app, monkeypatch, case, kind, expected):
    from commerce_hub.modules.integrations import performance_fixture
    original = performance_fixture.fixture_bundle
    def example(scenario, query):
        bundle = original(scenario, query)
        if case == "missing_fee":
            bundle["current"]["orders"][0]["fulfillmentCost"] = None
        elif case == "missing_ads":
            bundle["advertising"] = None
        elif case == "zero_clicks":
            for row in bundle["current"]["rows"]:
                row.update(clicks=0, attributedOrders=0, attributedSalesCents=0)
        else:
            bundle["baseline"]["mature"] = False
        return bundle
    monkeypatch.setattr(performance_fixture, "fixture_bundle", example)
    _, base = performance_web_app
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    login(page, base)
    page.goto(base + "/workbench/" + kind)
    root = page.locator('[data-performance="'+kind+'"]')
    expect(root.locator('select[name="storeId"] option')).to_have_count(1)
    root.locator('[name="dateFrom"]').fill("2026-11-10")
    root.locator('[name="dateTo"]').fill("2026-11-11")
    if case == "missing_ads":
        root.locator('[name="includeAdvertising"]').check()
    if case == "immature":
        root.locator('[name="compare"]').check()
    root.locator('[data-capture]').click()
    expect(root.locator('[data-query-status]')).to_contain_text("数据已冻结", timeout=20000)
    root.locator('[data-report]').click()
    expect(root.locator('[data-result-status]')).to_contain_text("SUCCEEDED", timeout=30000)
    expect(root.locator('[data-kpis]')).to_contain_text(expected)
    if case == "missing_fee":
        expect(root.locator('[data-result-status]')).to_contain_text("PARTIAL")
        expect(root.locator('[data-composition]')).to_contain_text("缺项")
    elif case == "missing_ads":
        expect(root.locator('[data-metric-rows] tr').filter(has_text="广告后贡献")).to_contain_text("—")
    elif case == "zero_clicks":
        expect(root.locator('[data-metric-rows] tr').filter(has_text="每次点击成本 CPC")).to_contain_text("—")
    else:
        expect(root.locator('[data-gaps]')).not_to_contain_text("没有登记数据缺口")
    page.screenshot(path=str(Path(__file__).parents[2]/"docs/delivery/screenshots"/(case+".png")), full_page=True)
    page.close()


def test_review_rejection_keeps_only_rules_in_page(browser, seeded, request):
    from tests.integration.test_performance_ai import RecordingGateway
    seeded.settings = seeded.settings.model_copy(update={"performance_source_mode": "fixture", "performance_diagnostics_enabled": True})
    c, base = request.getfixturevalue("web_app")
    gateway = RecordingGateway(reject=True)
    c.gateway = c.runner.gateway = c.analyses.gateway = gateway
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    login(page, base)
    page.goto(base + "/workbench/finance")
    root = page.locator('[data-performance="finance"]')
    expect(root.locator('select[name="storeId"] option')).to_have_count(1)
    root.locator('[name="dateFrom"]').fill("2026-11-10")
    root.locator('[name="dateTo"]').fill("2026-11-11")
    root.locator('[name="compare"]').check()
    root.locator('[name="question"]').fill("核对贡献变化和限制")
    root.locator('[data-capture]').click()
    expect(root.locator('[data-query-status]')).to_contain_text("数据已冻结", timeout=20000)
    root.locator('[data-diagnose]').click()
    expect(root.locator('[data-result-status]')).to_contain_text("DEGRADED", timeout=30000)
    expect(root.locator('[data-ai-result]')).not_to_contain_text("computed-fact")
    expect(root.locator('[data-kpis]')).to_contain_text("50.00")
    assert len(gateway.requests) == 2
    page.close()
