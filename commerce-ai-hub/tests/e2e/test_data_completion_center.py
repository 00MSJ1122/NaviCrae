from playwright.sync_api import expect
from tests.e2e.test_inventory_explorer import login


def test_center_unknown_zero_partial_completion_and_header_time(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    login(page, base)
    page.get_by_role("link", name="补货工作台", exact=True).click()
    page.locator("#inventory-name").fill("Tee")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    page.get_by_role("link", name="数据补录中心", exact=True).click()
    expect(page.get_by_role("heading", name="缺失数据补录中心")).to_be_visible()
    expect(page.locator(".collection-time")).to_contain_text("2026/11/13")
    item = page.locator("tr.item").filter(has_text="TEE-R-L").first
    expect(item).to_be_visible()
    expect(page.get_by_role("dialog", name="补齐记录数据")).to_have_count(0)
    item.get_by_role("button", name="操作", exact=False).click()
    expect(page.locator("#manual-unitCost")).to_have_value("")
    expect(page.locator("#manual-supplierName")).to_have_attribute("type", "text")
    expect(page.locator("#manual-currency")).to_have_value("")
    page.locator("#manual-unitCost").fill("0")
    page.locator("#manual-currency").fill("CNY")
    page.locator("#manual-reason").fill("人工核实免费样品，币种人民币")
    page.get_by_role("button", name="保存补录并重新计算").click()
    expect(page.get_by_role("status")).to_contain_text("补录已保存")
    page.locator("tr.item").filter(has_text="TEE-R-L").first.get_by_role("button", name="操作", exact=False).click()
    expect(page.locator("#manual-unitCost")).to_have_count(0)
    expect(page.get_by_test_id("input-completion")).not_to_contain_text("采购单价（元/件）")
    expect(page.get_by_test_id("input-completion")).to_contain_text("人工核实免费样品，币种人民币")
    page.locator("#assistant-launcher").click()
    expect(page.locator("#assistant-panel")).to_be_visible()
    page.locator("#assistant-close").click()
    expect(page.get_by_test_id("input-completion")).to_contain_text("人工核实免费样品，币种人民币")
    page.get_by_role("dialog", name="补齐记录数据").get_by_role("button", name="关闭", exact=True).click()
    page.get_by_role("link", name="产品库存查询", exact=True).click()
    expect(page.locator("#inventory-name")).to_have_value("Tee")
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    assert not errors
    page.close()


def test_inventory_collection_time_only_in_page_heading(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    login(page, base)
    page.goto(base + "/workbench/replenishment")
    expect(page.locator(".heading-right")).to_contain_text("数据更新于")
    expect(page.locator(".heading-right")).to_contain_text("2026/11/13")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    expect(page.get_by_test_id("inventory-results")).not_to_contain_text("采集时间")
    page.close()
