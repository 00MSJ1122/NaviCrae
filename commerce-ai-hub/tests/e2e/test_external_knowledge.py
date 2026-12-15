from playwright.sync_api import expect
from test_workbench import login


def test_live_backend_reference_panel_escapes_text_without_approving_policy(browser, web_app):
    c, base = web_app

    async def reference(query, limit):
        return {
            "mode": "REFERENCE_ONLY",
            "approvedForBusinessDecision": False,
            "filteredCount": 1,
            "hits": [
                {
                    "title": "字段材料",
                    "section": "订单字段",
                    "source": "curriculum/demo.md",
                    "version": "v1",
                    "text": "订单字段 <img src=x onerror=window.__kbXss=1>",
                }
            ],
        }

    c.external_knowledge.search = reference
    page = browser.new_page()
    login(page, base)
    page.locator("#knowledge-query").fill("订单字段")
    page.get_by_role("button", name="检索外部参考", exact=True).click()
    expect(page.locator("#knowledge-results")).to_contain_text("未审批为业务政策")
    expect(page.locator("#knowledge-results")).to_contain_text("<img")
    assert page.locator("#knowledge-results img").count() == 0
    assert page.evaluate("window.__kbXss") is None
    expect(page.locator("#formal-answer")).to_be_hidden()
    page.get_by_role("button", name="退出登录", exact=True).click()
    expect(page).to_have_url(base + "/login")
    page.close()
