from playwright.sync_api import expect
from tests.integration.test_operations_runtime import publish_demo
from tests.e2e.test_workspace_modules import login


def test_operations_automatically_show_paginated_record_problems(browser, web_app, seeded):
    c, base = web_app
    import json
    from commerce_hub.foundation.paths import ROOT
    from commerce_hub.modules.integrations.operations import publish_operations

    bundle = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    template = bundle["resources"]["inventory"]["records"][0]
    bundle["resources"]["inventory"]["records"] = [
        {**template, "id": f"inventory:{number:03}", "sku": f"SKU-{number:03}", "reserved": None}
        for number in range(27)
    ]
    publish_operations(c, seeded.scope, bundle)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    login(page, base)
    page.goto(base + "/workbench/operations?agent=supply")
    expect(page.locator("#ops-heading")).to_have_text("供应运营分析")
    expect(page.locator("#ops-mode, #ops-subtitle, #ops-source-time")).to_have_count(0)
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    expect(page.locator("#ops-capture")).to_have_count(0)
    page.locator("#ops-question").fill("核查运输、到仓和库存风险")
    requests = []
    page.on("request", lambda request: requests.append(request.url) if request.method == "POST" else None)
    page.locator("#ops-run").click()
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    expect(page.locator("#ops-coverage-panel")).to_be_visible()
    expect(page.locator("#ops-records")).to_contain_text("库存")
    expect(page.locator("#ops-record-pagination")).to_contain_text("共 ")
    expect(page.locator("#ops-records tr")).to_have_count(10)
    expect(page.locator("#ops-stages, #ops-metrics, #ops-findings, #ops-gaps, #ops-answer")).to_have_count(0)
    expect(page.locator("#ops-records tr button")).to_have_count(10)
    page.locator("#ops-records tr button").first.click()
    expect(page.locator("#ops-handling")).to_be_visible()
    page.locator("#ops-handling-note").fill("已核对来源记录，安排责任人补齐并复查")
    page.locator("#ops-handling-state").select_option("PENDING_RECHECK")
    page.locator("#ops-handling-save").click()
    expect(page.locator("#ops-handling-status")).to_have_text("处理记录已保存")
    expect(page.locator("#ops-handling-history")).to_contain_text("已核对来源记录")
    page.locator("#ops-handling-close").click()
    expect(page.locator("#ops-records tr").first).to_contain_text("已核对，待复查")
    initial = page.locator("#ops-records").inner_text()
    page.locator("#ops-record-pagination").get_by_role("button", name="下一页").click()
    expect(page.locator("#ops-record-pagination")).to_contain_text("第 2 /")
    assert page.locator("#ops-records").inner_text() != initial
    assert len([url for url in requests if url.endswith("/operations/analyses")]) == 1
    assert not [url for url in requests if url.endswith("/captures")]
    page.locator("#ops-record-pagination select").select_option("5")
    expect(page.locator("#ops-records tr")).to_have_count(5)
    expect(page.locator("#ops-record-pagination")).to_contain_text("第 1 /")
    page.locator("#ops-coverage-pagination").get_by_role("button", name="下一页").click()
    expect(page.locator("#ops-coverage-pagination")).to_contain_text("第 2 /")
    for width in [1280, 1440, 1735]:
        page.set_viewport_size({"width": width, "height": 1000})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#ops-agent").select_option("SERVICE_OPERATIONS")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    expect(page.locator("#ops-records")).to_contain_text("客户与售后")
    expect(page.locator("#ops-records")).not_to_contain_text("missing")
    page.locator("#ops-records tr button").first.click()
    expect(page.locator("#ops-handling")).to_be_visible()
    page.locator("#ops-handling-note").fill("售后资料已核对，等待责任人跟进")
    page.locator("#ops-handling-save").click()
    expect(page.locator("#ops-handling-status")).to_have_text("处理记录已保存")
    page.locator("#ops-handling-close").click()
    page.locator("#ops-question").fill("改查其他问题")
    expect(page.locator("#ops-coverage-panel")).to_be_hidden()
    expect(page.locator("#ops-result")).to_be_hidden()
    assert not errors
    page.close()


def test_first_live_query_does_not_require_manual_capture(browser, web_app, seeded):
    c, base = web_app
    publish_demo(c, seeded.scope)
    page = browser.new_page()

    def live_config(route):
        response = route.fetch()
        body = response.json()
        body["sourceMode"] = "erp-readonly"
        body["stores"][0]["captureRequired"] = True
        route.fulfill(response=response, json=body)

    page.route("**/api/v1/operations/config", live_config)
    login(page, base)
    page.goto(base + "/workbench/operations?agent=supply")
    expect(page.locator("#ops-mode, #ops-source-time")).to_have_count(0)
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    expect(page.locator("#ops-run")).to_be_enabled()
    expect(page.get_by_text("更新业务数据", exact=True)).to_have_count(0)
    page.close()


def test_switching_authorized_store_clears_previous_result(browser, web_app, seeded):
    import json
    from commerce_hub.contracts.identity import AuthorizedScope
    from commerce_hub.infrastructure.mysql import Actor
    from commerce_hub.foundation.paths import ROOT
    from commerce_hub.modules.integrations.operations import publish_operations

    c, base = web_app
    publish_demo(c, seeded.scope)
    with c.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.store_ids = ["SA", "SB"]
        actor.auth_epoch += 1
        scope = AuthorizedScope(actor.id, actor.tenant_id, actor.environment, tuple(actor.store_ids), actor.auth_epoch)
    other = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    other["storeId"] = "SB"
    publish_operations(c, scope, other)
    page = browser.new_page()
    login(page, base)
    page.goto(base + "/workbench/operations?agent=supply&store=SA")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    page.locator("#ops-store").select_option("SB")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    expect(page.locator("#ops-store")).to_have_value("SB")
    expect(page.locator("#ops-record-pagination")).to_contain_text("第 1 /")
    page.close()


def test_leaving_a_queued_analysis_stops_polling_and_failed_task_can_retry(browser, web_app, seeded):
    c, base = web_app
    publish_demo(c, seeded.scope)
    page = browser.new_page()
    requests, errors = [], []
    page.on("request", lambda request: requests.append(request.url))
    page.on("pageerror", lambda error: errors.append(str(error)))
    login(page, base)
    # Keep the real auth/config path; only the analysis job remains queued.
    page.route("**/api/v1/operations/snapshots", lambda route: route.fulfill(
        json={"analysisId": "queued-analysis", "state": "PENDING", "snapshotReused": True}))
    page.route("**/api/v1/operations/analyses/queued-analysis", lambda route: route.fulfill(
        json={"analysisId": "queued-analysis", "state": "PENDING"}))
    page.goto(base + "/workbench/operations?agent=supply")
    expect(page.locator("#ops-progress")).to_contain_text("已排队")
    page.locator("#ops-question").fill("核查新的业务问题")
    count = len([url for url in requests if url.endswith("/analyses/queued-analysis")])
    page.wait_for_timeout(1600)
    assert len([url for url in requests if url.endswith("/analyses/queued-analysis")]) == count
    assert not [url for url in requests if "/analyses/null" in url]
    page.route("**/api/v1/operations/analyses", lambda route: route.fulfill(
        json={"analysisId": "failed-analysis", "state": "PENDING"}))
    page.route("**/api/v1/operations/analyses/failed-analysis", lambda route: route.fulfill(
        json={"analysisId": "failed-analysis", "state": "FAILED"}))
    page.locator("#ops-run").click()
    expect(page.locator("#ops-error")).to_contain_text("本次核查未完成")
    expect(page.locator("#ops-run")).to_be_enabled()
    assert not [url for url in requests if url.endswith("/failed-analysis/records")]
    assert not errors
    page.close()
