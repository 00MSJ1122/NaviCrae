from playwright.sync_api import expect
from workspace_helpers import pick, advanced


def wait_for_intercept(page, pending):
    import time

    deadline = time.monotonic() + 10
    while not pending and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert pending, "expected inventory request interception"


def expand_groups(page):
    while page.locator(".inventory-tree details:not([open]) > summary:visible").count():
        page.locator(".inventory-tree details:not([open]) > summary:visible").first.click()


def login(page, base, user="support-a"):
    page.goto(base + "/login")
    page.locator("#username").fill(user)
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.wait_for_function("() => Boolean(window.hubAssistant)")


def test_inventory_multidimensional_readonly_query(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    requests = []
    page.on("request", lambda r: requests.append(r.url))
    login(page, base)
    page.goto(base + "/workbench/replenishment")
    expect(page.get_by_role("heading", name="产品库存与补货查询")).to_be_visible()
    expect(page.locator("#inventory-date-from")).to_have_value("2026-11-01")
    pick(page, "#inventory-products", "TEE")
    pick(page, "#inventory-colors", *["red", "blue"])
    pick(page, "#inventory-sizes", "M")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible(timeout=15000)
    expect(page.get_by_test_id("inventory-leaf")).to_have_count(3)
    expect(page.get_by_test_id("inventory-results")).to_contain_text("TEE-R-M")
    expect(page.get_by_test_id("inventory-results")).to_contain_text("TEE-B-M")
    expect(page.get_by_test_id("inventory-results")).not_to_contain_text("TEE-R-L")
    pick(page, "#inventory-warehouses", "W1")
    expect(page.get_by_test_id("inventory-results")).not_to_be_visible()
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-leaf")).to_have_count(1)
    expect(page.get_by_test_id("inventory-leaf")).to_have_class("DANGER")
    expand_groups(page)
    page.get_by_role("button", name="查看 TEE-R-M W1 SA").click()
    page.get_by_test_id("inventory-detail").locator(".metric").filter(has_text="售罄率").click()
    expect(page.get_by_test_id("inventory-detail")).to_contain_text("期间销量 / (期初可售库存")
    expect(page.get_by_test_id("inventory-detail")).to_contain_text("其他仓库参考")
    expect(page.get_by_test_id("inventory-detail")).to_contain_text("South")
    expect(page.get_by_test_id("inventory-detail").locator(".metric")).to_have_count(27)
    page.get_by_role("button", name="关闭详情").click()
    expect(page.locator(".inventory-tree").first).to_be_visible()
    page.get_by_role("button", name="收起全部", exact=True).click()
    expect(page.get_by_test_id("inventory-leaf")).not_to_be_visible()
    page.get_by_role("button", name="展开全部", exact=True).click()
    expect(page.get_by_test_id("inventory-leaf")).to_be_visible()
    expect(page.locator(".results > .summary")).to_have_count(0)
    assert not any("/analyses" in url or "/proposals" in url for url in requests)
    page.close()


def test_inventory_pagination_unknown_and_filter_invalidation(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    page.goto(base + "/workbench/replenishment")
    advanced(page)
    page.locator("#inventory-page-size").select_option("1")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-leaf")).to_have_count(1)
    expect(page.locator("#inventory-pagination")).to_contain_text("匹配")
    first = page.get_by_test_id("inventory-leaf").get_attribute("data-row-id")
    page.get_by_role("button", name="下一页").click()
    expect(page.get_by_test_id("inventory-leaf")).not_to_have_attribute("data-row-id", first)
    pick(page, "#inventory-products", "SOCK")
    expect(page.get_by_test_id("inventory-results")).not_to_be_visible()
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-leaf")).to_contain_text("未知")
    page.close()


def test_inventory_store_switch_ignores_inflight_result(browser, web_app, seeded):
    from commerce_hub.infrastructure.mysql import Actor

    c, base = web_app
    with c.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.store_ids = ["SA", "SB"]
        actor.auth_epoch += 1
    page = browser.new_page()
    login(page, base)
    page.goto(base + "/workbench/replenishment")
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    pick(page, "#inventory-stores", "SA")
    pending = []

    def hold(route):
        pending.append((route, route.fetch()))

    page.route("**/api/v1/replenishment/inventory/query", hold)
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_role("status")).to_be_visible()
    wait_for_intercept(page, pending)
    expect(page.locator('#inventory-stores')).to_contain_text('SA')
    pick(page, "#inventory-stores", "SB")
    assert pending
    with page.expect_response("**/api/v1/replenishment/inventory/query"):
        route, response = pending.pop()
        route.fulfill(response=response)
    page.unroute("**/api/v1/replenishment/inventory/query", hold)
    expect(page.get_by_test_id("inventory-results")).not_to_be_visible()
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    for row_id in page.get_by_test_id("inventory-leaf").evaluate_all(
        "(rows) => rows.map(r=>r.dataset.rowId)"
    ):
        assert row_id.endswith("|SB")
    expect(page.get_by_test_id("inventory-results")).not_to_contain_text("Demo One")
    page.close()


def test_inventory_capture_retry_keeps_filters_and_dates(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    queries, captures, configs = [], [], []

    def configuration(route):
        response = route.fetch()
        body = response.json()
        configs.append(body)
        if captures:
            body["defaultDateFrom"] = "2026-11-02"
            body["defaultDateTo"] = "2026-11-09"
        route.fulfill(response=response, json=body)

    def query(route):
        queries.append(route.request.post_data_json)
        if len(queries) == 1:
            route.fulfill(status=409, json={"error": {"code": "INVENTORY_WINDOW_CAPTURE_REQUIRED"}})
        else:
            route.continue_()

    page.route("**/api/v1/replenishment/inventory/config", configuration)
    page.goto(base + "/workbench/replenishment")
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    page.route("**/api/v1/replenishment/inventory/query", query)
    page.route("**/api/v1/replenishment/inventory/capture", lambda route: captures.append(route))
    pick(page, "#inventory-products", "TEE")
    pick(page, "#inventory-stores", "SA")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text("只读采集 ERP")
    expect(page.get_by_role("status")).to_contain_text("180 秒")
    wait_for_intercept(page, captures)
    assert captures
    assert captures[0].request.post_data_json == {
        "dateFrom": "2026-11-01",
        "dateTo": "2026-11-10",
        "storeIds": ["SA"],
    }
    captures[0].fulfill(json={"snapshots": []})
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    expect(page.locator("#inventory-date-from")).to_have_value("2026-11-01")
    expect(page.locator("#inventory-date-to")).to_have_value("2026-11-10")
    assert queries[1]["productIds"] == ["TEE"]
    assert queries[1]["storeIds"] == ["SA"]
    assert queries[1]["dateTo"] == "2026-11-10"
    page.close()


def test_inventory_grouped_list_opens_other_warehouse_full_detail(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    page.goto(base + "/workbench/replenishment")
    advanced(page)
    pick(page, "#inventory-skus", "TEE-R-M")
    pick(page, "#inventory-warehouses", "W1")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    expect(page.locator(".inventory-tree details")).to_have_count(4)
    expect(page.get_by_test_id("inventory-leaf")).not_to_be_visible()
    expand_groups(page)
    page.get_by_role("button", name="查看 TEE-R-M W1 SA").click()
    page.get_by_role("button", name="查看其他仓完整详情 TEE-R-M W2 SA").click()
    expect(page.get_by_test_id("inventory-detail").locator("header")).to_contain_text("South")
    expect(page.get_by_test_id("inventory-detail").locator(".metric")).to_have_count(27)
    page.get_by_role("button", name="返回主查询行详情").click()
    expect(page.get_by_test_id("inventory-detail").locator("header")).to_contain_text("North")
    page.close()


def test_inventory_refresh_reads_only_selected_store(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)

    def cfg(route):
        response = route.fetch()
        body = response.json()
        body.update(sourceMode='erp-readonly', captureRequired=True, captureRequiredStoreIds=["SB"])
        route.fulfill(response=response, json=body)

    captures = []

    def capture(route):
        captures.append(route.request.post_data_json)
        route.fulfill(json={"snapshots": []})

    page.route("**/api/v1/replenishment/inventory/config", cfg)
    page.route("**/api/v1/replenishment/inventory/capture", capture)
    page.goto(base + "/workbench/replenishment")
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    assert captures == []  # Only SA is authorized; missing SB must not trigger a capture.
    captures.clear()
    pick(page, "#inventory-stores", "SA")
    advanced(page)
    pick(page, "#inventory-skus", "TEE-R-M")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    assert not captures
    page.get_by_role("button", name="重新读取最新数据").click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    assert len(captures) == 1 and captures[0]['storeIds'] == ['SA']
    expect(page.locator("#inventory-skus")).to_contain_text("TEE-R-M")
    expect(page.locator("#inventory-date-from")).to_have_value("2026-11-01")
    page.close()


def test_inventory_grouped_list_keeps_mixed_unit_records_separate(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)

    def mixed(route):
        response = route.fetch()
        body = response.json()
        for index, row in enumerate(body["rows"]):
            for key in ("stock", "available"):
                row["metrics"][key]["unit"] = "box" if index else "piece"
        route.fulfill(response=response, json=body)

    page.route("**/api/v1/replenishment/inventory/query", mixed)
    page.goto(base + "/workbench/replenishment")
    pick(page, "#inventory-products", "TEE")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.locator(".inventory-tree summary").first).to_contain_text("单位不同")
    expect(page.get_by_test_id("inventory-leaf")).to_have_count(4)
    page.close()
