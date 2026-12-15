from playwright.sync_api import expect
from tests.e2e.test_workspace_modules import login


def test_knowledge_and_assistant_paginate_and_clear_old_results(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    evidence = [{"sourceFilename": f"业务资料{number:02}.md", "title": "业务流程",
                 "text": f"资料内容{number:02}", "reviewStatus": "APPROVED"} for number in range(12)]
    page.route("**/assistant/documents/search", lambda route: route.fulfill(json={"evidence": evidence}))
    page.route("**/assistant/ask", lambda route: route.fulfill(json={
        "route": "DOCUMENT_QA", "status": "ANSWERED", "answer": "查询完成", "usage": {}, "evidence": evidence,
    }))
    login(page, base)
    page.locator(".hub-nav").get_by_role("link", name="业务知识库", exact=True).click()
    page.locator("#company-search-query").fill("业务流程")
    page.locator("#company-search-submit").click()
    expect(page.locator("#company-search-results article")).to_have_count(5)
    pager = page.get_by_role("navigation", name="公司资料分页", exact=True)
    expect(pager).to_contain_text("共 12 条")
    pager.get_by_role("button", name="下一页").click()
    expect(page.locator("#company-search-results")).to_contain_text("业务资料05.md")
    pager.get_by_role("button", name="下一页").click()
    expect(page.locator("#company-search-results article")).to_have_count(2)
    page.locator("#company-search-query").fill("另一个问题")
    expect(pager).to_have_count(0)
    expect(page.locator("#company-search-results")).to_be_empty()

    page.locator("#assistant-launcher").click()
    page.locator("#assistant-question").fill("业务流程")
    page.locator("#assistant-submit").click()
    page.locator(".assistant-sources summary").click()
    expect(page.locator(".assistant-evidence article")).to_have_count(5)
    assistant_pager = page.get_by_role("navigation", name="回答依据分页", exact=True)
    assistant_pager.get_by_role("button", name="下一页").click()
    expect(page.locator(".assistant-evidence")).to_contain_text("业务资料05.md")
    page.locator("#assistant-close").click()
    page.locator("#assistant-launcher").click()
    expect(assistant_pager).to_contain_text("第 2 / 3 页")
    page.locator("#assistant-question").fill("修改问题")
    expect(assistant_pager).to_contain_text("第 2 / 3 页")
    page.locator("#assistant-new").click()
    expect(assistant_pager).to_have_count(0)
    expect(page.locator(".assistant-evidence")).to_have_count(0)
    page.close()


def test_warehouse_queries_paginate_filter_and_keep_record_selection(browser, web_app):
    from urllib.parse import parse_qs, urlsplit
    from commerce_hub.modules.collaboration.application.form_catalog import CATALOG

    _, base = web_app
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    requests = []

    def respond(route):
        url = urlsplit(route.request.url)
        if url.path.endswith("/catalog"):
            value = {"types": [{"businessType": key, **definition} for key, definition in CATALOG.items()],
                     "roles": [], "stores": [{"id": "SA", "name": "授权店铺"}], "writeEnabled": False}
        elif url.path.endswith("/references"):
            value = {"items": [{"id": number, "name": f"业务仓库{number:02}"} for number in range(23)]}
        elif url.path.endswith("/freight-rules"):
            return route.continue_()
        elif url.path.endswith("/business-forms"):
            query = parse_qs(url.query)
            requests.append(query)
            number = int(query.get("page", [1])[0])
            size = int(query.get("pageSize", [10])[0])
            state = query.get("state", [""])[0]
            rows = [{"id": f"FORM-{index:02}", "label": f"签收入库单 {index:02}", "revision": 1,
                     "state": "NEEDS_COMPLETION" if index % 2 else "PENDING_APPROVAL"} for index in range(23)]
            rows = [row for row in rows if not state or row["state"] == state]
            value = {"items": rows[(number - 1) * size:number * size],
                     "pagination": {"page": number, "pageSize": size, "totalRows": len(rows)}}
        else:
            raise AssertionError(url.path)
        route.fulfill(json=value)

    page.route("**/api/v1/business-forms**", respond)
    login(page, base)
    page.locator(".hub-nav").get_by_role("link", name="仓储物流业务", exact=True).click()
    expect(page.locator("#forms-list button")).to_have_count(10)
    pager = page.get_by_role("navigation", name="仓储单据分页", exact=True)
    pager.get_by_role("button", name="下一页").click()
    expect(page.locator("#forms-list")).to_contain_text("FORM-10")
    expect(pager).to_contain_text("第 2 / 3 页")
    page.locator("#form-filter").select_option("NEEDS_COMPLETION")
    expect(pager).to_contain_text("第 1 / 2 页")
    expect(page.locator("#forms-list")).not_to_contain_text("待审批")
    assert requests[-1]["page"] == ["1"]
    assert requests[-1]["state"] == ["NEEDS_COMPLETION"]
    page.locator("#warehouse-directory").click()
    expect(page.locator("#form-tool-result tbody tr")).to_have_count(10)
    tool_pager = page.get_by_role("navigation", name="仓储查询分页", exact=True)
    tool_pager.get_by_role("button", name="下一页").click()
    expect(page.locator("#form-tool-result")).to_contain_text("业务仓库10")
    tool_pager.get_by_role("button", name="下一页").click()
    expect(page.locator("#form-tool-result tbody tr")).to_have_count(3)
    for width in [1280, 1440, 1735]:
        page.set_viewport_size({"width": width, "height": 1000})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.close()
