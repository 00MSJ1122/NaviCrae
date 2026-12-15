import json

from playwright.sync_api import expect

from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.paths import ROOT
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.modules.integrations.operations import publish_operations
from tests.e2e.test_inventory_explorer import login


def test_inventory_loads_saved_data_on_entry_and_reentry_with_all_groups_closed(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    calls, errors = [], []
    page.on("request", lambda r: calls.append(r.url) if r.method == "POST" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    login(page, base)
    page.goto(base + "/workbench/replenishment")
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    expect(page.locator(".inventory-tree details[open]")).to_have_count(0)
    expect(page.locator(".query-notices, .inventory-explorer > .source-strip")).to_have_count(0)
    warehouse_buttons = page.locator(".warehouse-tags button")
    assert warehouse_buttons.count() > 0
    assert len(set(round(r["y"]) for r in warehouse_buttons.evaluate_all(
        "buttons => buttons.map(b=>b.getBoundingClientRect().toJSON())"))) == 1
    expect(warehouse_buttons.first).not_to_contain_text("更新于")
    page.get_by_role("button", name="展开全部", exact=True).click()
    assert page.locator(".inventory-tree details[open]").count() > 0
    page.get_by_role("link", name="数据补录中心", exact=True).click()
    expect(page.locator(".completion-center .module-heading p, .completion-center > nav")).to_have_count(0)
    expect(page.locator(".completion-center footer")).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/inventory/query")):
        page.get_by_role("link", name="产品库存查询", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    expect(page.locator(".inventory-tree details[open]")).to_have_count(0)
    page.reload()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    expect(page.locator(".inventory-tree details[open]")).to_have_count(0)
    assert len([url for url in calls if url.endswith("/inventory/query")]) >= 3
    assert not [url for url in calls if url.endswith("/inventory/capture")]
    assert not errors
    page.close()


def test_operations_restore_durable_separate_store_and_scenario_snapshots(browser, web_app, seeded):
    c, base = web_app
    with c.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.store_ids = ["SA", "SB"]
        actor.auth_epoch += 1
        scope = AuthorizedScope(actor.id, actor.tenant_id, actor.environment,
                                tuple(actor.store_ids), actor.auth_epoch)
    bundle = json.loads((ROOT / "fixtures/operations/demo.json").read_text("utf8"))
    for sid in ["SA", "SB"]:
        publish_operations(c, scope, {**bundle, "storeId": sid})
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    snapshots, writes, errors = [], [], []
    page.on("response", lambda r: snapshots.append(r.json()) if r.url.endswith("/operations/snapshots") else None)
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    login(page, base)
    page.goto(base + "/workbench/operations?agent=supply&store=SA")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    first = snapshots[-1]["analysisId"]
    page.locator("#ops-store").select_option("SB")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    other_store = snapshots[-1]["analysisId"]
    assert other_store != first
    page.locator("#ops-agent").select_option("SERVICE_OPERATIONS")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    service = snapshots[-1]["analysisId"]
    assert service not in [first, other_store]
    page.locator("#ops-agent").select_option("SUPPLY_OPERATIONS")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    assert snapshots[-1]["analysisId"] == other_store
    assert snapshots[-1]["snapshotReused"] is True
    page.locator("#ops-store").select_option("SA")
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    assert snapshots[-1]["analysisId"] == first
    page.reload()
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    assert snapshots[-1]["analysisId"] == first and snapshots[-1]["snapshotReused"] is True
    page.locator(".hub-nav").get_by_role("link", name="业务知识库", exact=True).click()
    expect(page.locator(".knowledge-module .module-heading-tag")).to_have_count(0)
    page.locator(".hub-nav").get_by_role("link", name="仓储物流业务", exact=True).click()
    expect(page.locator("#form-captured")).to_have_count(0)
    page.locator(".hub-nav").get_by_role("link", name="供应运营分析", exact=True).click()
    expect(page.locator("#ops-result")).to_be_visible(timeout=30000)
    assert snapshots[-1]["analysisId"] == first
    assert not [url for url in writes if url.endswith("/operations/analyses") or url.endswith("/captures")]
    assert not errors
    page.close()
