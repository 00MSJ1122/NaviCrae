import time

from playwright.sync_api import expect

from tests.integration.test_unified_graph import rp_request


def test_blue_desktop_overview_resumes_records_without_new_analyses(browser, web_app, seeded):
    c, base = web_app
    aid = c.analyses.create(seeded.scope, rp_request(seeded), "overview-history")["analysisId"]
    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)["state"] not in {"DEGRADED", "SUCCEEDED"}:
        assert time.monotonic() < deadline
        time.sleep(.1)
    page = browser.new_page(viewport={"width":1440,"height":1000})
    errors, posts = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/login")
    page.locator("#username").fill("support-a")
    page.locator("#password").fill("synthetic-test-password")
    page.get_by_role("button", name="登录", exact=True).click()
    expect(page.locator("#actor-label")).not_to_have_text("正在获取身份")
    page.locator("#assistant-launcher").click()
    page.locator("#assistant-question").fill("保留蓝色工作台中的客服草稿")
    page.locator("#assistant-close").click()
    page.get_by_role("link", name="工作台概览", exact=True).click()
    expect(page.locator('[data-count="replenishment"]')).to_have_text("1", timeout=30000)
    expect(page.locator("#hub-record-rows")).to_contain_text("SKU-A")
    page.locator("#hub-record-search").fill("没有匹配的数据")
    page.locator("#hub-record-filter button[type=submit]").click()
    expect(page.locator("#hub-record-rows")).to_contain_text("没有匹配记录")
    page.locator("#hub-record-reset").click()
    page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
    page.locator("#hub-record-rows button").click()
    expect(page.locator("#replenishment-app h1:visible")).to_have_text("SKU-A", timeout=30000)
    expect(page).to_have_url(base + "/workbench/replenishment?view=sku&analysisId=" + aid)
    expect(page.get_by_test_id("replenishment-mode")).to_have_text("回放模式 · 非真实AI验收")
    assert not posts, posts
    page.reload()
    expect(page.locator("#replenishment-app h1:visible")).to_have_text("SKU-A", timeout=30000)
    assert not posts, posts
    page.get_by_role("link", name="工作台概览", exact=True).click()
    page.locator('[data-metric="pending"]').click()
    expect(page.locator("#hub-record-rows")).to_contain_text("没有匹配记录")
    page.locator("#hub-record-reset").click()
    page.locator("#assistant-launcher").click()
    expect(page.locator("#assistant-question")).to_have_value("")  # A full reload starts a fresh draft.
    page.locator("#assistant-question").fill("收起后再打开保留")
    page.locator("#assistant-close").click()
    page.locator("#assistant-launcher").click()
    expect(page.locator("#assistant-question")).to_have_value("收起后再打开保留")
    page.locator("#assistant-close").click()
    page.locator(".hub-menu").click()
    expect(page.locator("body")).to_have_class("hub-sidebar-collapsed")
    page.locator(".hub-menu").click()
    for width in [1280,1440,1735]:
        page.set_viewport_size({"width":width,"height":1000})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
    assert not errors, errors
    page.close()
