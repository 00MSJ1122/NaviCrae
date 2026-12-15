from playwright.sync_api import expect

from tests.integration.test_assistant_documents import components, packet
from tests.integration.test_operations_runtime import publish_demo


def login(page, base, user="support-a", password="synthetic-test-password"):
    page.goto(base + "/login")
    page.locator("#username").fill(user)
    page.locator("#password").fill(password)
    page.get_by_role("button", name="登录", exact=True).click()
    expect(page).to_have_url(base + "/workbench")
    page.wait_for_function("() => Boolean(window.hubWorkspace)")


def test_modules_keep_shared_shell_assistant_and_desktop_layout(browser, web_app, seeded):
    c, base = web_app
    publish_demo(c, seeded.scope)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    login(page, base)
    page.evaluate("window.__workspaceMarker = 'kept'")
    page.locator("#assistant-launcher").click()
    page.locator("#assistant-question").fill("保留查询内容")
    page.locator("#assistant-close").click()
    for label, panel in [("供应运营分析", "operations"), ("履约与售后分析", "operations"), ("仓储物流业务", "forms"), ("业务知识库", "knowledge"), ("数据补录中心", "replenishment")]:
        page.locator(".hub-nav").get_by_role("link", name=label, exact=True).click()
        expect(page.locator("body")).to_have_attribute("data-agent", panel)
        expect(page.locator(".hub-nav .is-active").filter(has_text=label)).to_have_count(1)
        assert page.evaluate("window.__workspaceMarker") == "kept"
        for width in [1280, 1440, 1735]:
            page.set_viewport_size({"width": width, "height": 1000})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
    page.locator("#assistant-launcher").click()
    expect(page.locator("#assistant-question")).to_have_value("保留查询内容")
    page.locator("#assistant-close").click()
    page.locator(".hub-nav").get_by_role("link", name="供应运营分析", exact=True).click()
    expect(page.locator("#ops-heading")).to_have_text("供应运营分析")
    page.locator("#ops-agent").select_option("SERVICE_OPERATIONS")
    expect(page).to_have_url(base + "/workbench/operations?agent=service&store=SA")
    expect(page.locator("#ops-heading")).to_have_text("履约与售后分析")
    page.reload()
    expect(page.locator("#operations-workbench")).to_be_visible()
    expect(page.locator("#ops-agent")).to_have_value("SERVICE_OPERATIONS")
    assert not errors
    page.close()


def test_knowledge_page_search_source_and_input_invalidation(browser, web_app, seeded):
    publisher, _ = components(seeded)
    publisher.publish(seeded.scope, packet(
        sourceFilename="员工制度.md",
        markdown="# 员工手册\n## 年假\n员工年假按**已批准规则**办理。\n\n"
        "| 办理事项 | 所需材料 |\n| --- | --- |\n| 年假申请 | 休假交接记录 |\n"
        "## 薪酬\n薪酬内部审核流程 SECRET-SALARY。",
    ))
    _, base = web_app
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    login(page, base)
    page.locator(".hub-nav").get_by_role("link", name="业务知识库", exact=True).click()
    page.locator("#company-search-query").fill("员工年假")
    page.locator("#company-search-submit").click()
    expect(page.locator("#company-search-results")).to_contain_text("员工制度.md")
    expect(page.locator("#company-search-results")).not_to_contain_text("SECRET-SALARY")
    expect(page.locator("#company-search-results h4")).to_have_text("年假")
    expect(page.locator("#company-search-results table")).to_contain_text("休假交接记录")
    expect(page.locator("#company-search-results strong")).to_have_text("已批准规则")
    page.locator("#company-search-results button").first.click()
    expect(page.locator("#company-source-dialog")).to_be_visible()
    expect(page.locator("#company-source-text")).to_contain_text("员工年假")
    page.keyboard.press("Escape")
    expect(page.locator("#company-source-dialog")).to_be_hidden()
    page.locator("#company-search-query").fill("其他事项")
    expect(page.locator("#company-search-results")).to_be_empty()
    expect(page.locator("#company-search-status")).to_have_text("等待查询")
    page.close()


def test_warehouse_completion_approval_and_manual_submit_in_shared_shell(browser, web_app, seeded):
    from copy import deepcopy
    from urllib.parse import urlsplit

    from commerce_hub.modules.collaboration.application.form_catalog import CATALOG

    _, base = web_app
    writes = []
    generated = False
    form = {
        "id": "WORKSPACE-FORM-TEST",
        "businessType": "INBOUND_ORDER",
        "label": "签收入库单",
        "effect": CATALOG["INBOUND_ORDER"]["effect"],
        "state": "NEEDS_COMPLETION",
        "revision": 1,
        "storeIds": ["SA"],
        "createdBy": seeded.scope.actor_id,
        "approvedBy": None,
        "capturedAt": "2026-11-16T12:00:00Z",
        "provenance": {},
        "events": [],
        "issues": [{"label": "数量", "reason": "未知，请人工补齐"}],
        "source": {"extraction": {"warnings": []}},
        "execution": None,
        "values": {
            "receipt_no": "R-WORKSPACE-1",
            "warehouse_name": "仓库甲",
            "type": 0,
            "purchase_order_sn": "PO-7",
            "supplier_name": "供应商甲",
            "freight": None,
            "item_list": [{"sku": "0012", "quantity": None}],
        },
    }

    def intercept(page, roles):
        def respond(route):
            nonlocal generated
            request = route.request
            endpoint = urlsplit(request.url).path
            if endpoint.endswith("/catalog"):
                data = {
                    "types": [{"businessType": key, **deepcopy(value)} for key, value in CATALOG.items()],
                    "aliases": {},
                    "roles": roles,
                    "stores": [{"id": "SA", "name": "授权店铺"}],
                    "writeEnabled": True,
                }
            elif endpoint == "/api/v1/business-forms":
                data = {"items": [form] if generated else [],
                        "pagination": {"page": 1, "pageSize": 10, "totalRows": 1 if generated else 0}}
            elif endpoint.endswith("/freight-rules"):
                return route.continue_()
            elif endpoint.endswith("/extract"):
                assert request.post_data_json["sourceId"] == 7
                assert request.headers.get("idempotency-key")
                generated = True
                data = form
            elif endpoint.endswith("/approve"):
                assert roles == ["APPROVER"]
                assert request.post_data_json["revision"] == 2
                assert writes == []
                form.update(state="APPROVED", approvedBy="审批员工")
                data = form
            elif endpoint.endswith("/execute"):
                assert "EXECUTOR" in roles and form["state"] == "APPROVED"
                writes.append(request.post_data_json)
                form.update(
                    state="EXECUTED",
                    execution={"state": "SUCCEEDED", "erpNo": "BF-WORKSPACE-1", "erpStatus": "待入库"},
                )
                data = form["execution"]
            elif endpoint.endswith("/WORKSPACE-FORM-TEST"):
                if request.method == "PUT":
                    body = request.post_data_json
                    assert body["reason"] == "核对签收数量"
                    assert body["values"]["item_list"][0]["quantity"] == "12"
                    assert body["values"]["type"] == "0"
                    form.update(values=body["values"], revision=2, state="PENDING_APPROVAL", issues=[])
                data = form
            else:
                raise AssertionError("Unexpected warehouse API: " + endpoint)
            route.fulfill(status=200, json=deepcopy(data))

        page.route("**/api/v1/business-forms**", respond)

    analyst = browser.new_context(viewport={"width": 1440, "height": 1000})
    reviewer = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = analyst.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    intercept(page, ["ANALYST", "EXECUTOR"])
    login(page, base)
    page.locator(".hub-nav").get_by_role("link", name="仓储物流业务", exact=True).click()
    expect(page.locator("#form-kind")).to_have_value("INBOUND_ORDER")
    page.locator("#form-source-resource").select_option("purchase-orders")
    page.locator("#form-source-id").fill("7")
    page.locator("#form-source-text").fill("签收单号：R-WORKSPACE-1\n入库类型：0\nSKU,实收数量\n0012,")
    page.locator("#form-extract").click()
    quantity = page.locator('[data-field="item_list.0.quantity"]')
    expect(quantity).to_have_value("")
    expect(page.locator('[data-field="type"]')).to_have_value("0")
    expect(page.locator("#form-execute")).to_be_disabled()
    quantity.fill("12")
    page.locator("#form-save").click()
    expect(page.locator("#form-error")).to_contain_text("请填写补录或修改原因")
    expect(quantity).to_have_value("12")
    page.locator("#form-reason").fill("核对签收数量")
    page.locator("#form-save").click()
    expect(page.locator("#form-state")).to_have_text("待审批")
    expect(page.locator("#form-approve")).to_be_disabled()
    assert writes == []
    for width in [1280, 1440, 1735]:
        page.set_viewport_size({"width": width, "height": 1000})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    approver = reviewer.new_page()
    approver.on("pageerror", lambda error: errors.append(str(error)))
    intercept(approver, ["APPROVER"])
    login(approver, base, "support-approver", "synthetic-approver-password")
    approver.locator(".hub-nav").get_by_role("link", name="仓储物流业务", exact=True).click()
    approver.locator("#forms-list button").first.click()
    expect(approver.locator("#form-approve")).to_be_enabled()
    approver.locator("#form-approve").click()
    expect(approver.locator("#form-state")).to_have_text("待提交 ERP")
    expect(approver.locator("#form-execute")).to_be_disabled()
    assert writes == []

    page.reload()
    page.locator("#forms-list button").first.click()
    expect(page.locator("#form-execute")).to_be_enabled()
    page.locator("#form-execute").click()
    expect(page.locator("#form-receipt")).to_contain_text("ERP 单号：BF-WORKSPACE-1")
    expect(page.locator("#form-execute")).to_be_disabled()
    assert len(writes) == 1
    assert errors == []
    reviewer.close()
    analyst.close()
