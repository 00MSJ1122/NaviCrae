from playwright.sync_api import expect
from tests.e2e.test_inventory_explorer import login


def test_agent_switch_preserves_inputs_results_and_browser_history(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width":1440,"height":1000})
    errors, documents = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: documents.append(r.url) if r.resource_type == "document" else None)
    login(page, base)
    page.locator("#assistant-launcher").click()
    page.locator("#assistant-question").fill("保留客服问题，切换后继续处理")
    page.locator("#assistant-close").click()
    count = len(documents)
    page.get_by_role("link", name="补货工作台", exact=True).click()
    page.locator("#inventory-name").fill("Tee")
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible(timeout=30000)
    page.get_by_role("link", name="工作台概览", exact=True).click()
    page.go_back()
    expect(page.get_by_test_id("inventory-results")).to_be_visible()
    expect(page.locator("#inventory-name")).to_have_value("Tee")
    page.locator("#assistant-launcher").click()
    expect(page.locator("#assistant-question")).to_have_value("保留客服问题，切换后继续处理")
    expect(page.locator("#assistant-panel #assistant-form")).to_have_count(1)
    assert page.locator("#support-workbench").count() == 0
    assert len(documents) == count
    assert not errors
    page.close()


def test_shared_assistant_and_data_navigation(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width":1440,"height":1000})
    login(page, base)
    page.get_by_role("link", name="补货工作台", exact=True).click()
    page.locator("#assistant-launcher").click()
    page.locator("#assistant-question").fill("保留内部助手问题")
    page.locator("#assistant-close").click()
    page.get_by_role("link", name="数据补录中心", exact=True).click()
    expect(page.locator(".completion-center h1")).to_be_visible()
    page.locator("#assistant-launcher").click()
    expect(page.locator("#assistant-question")).to_have_value("保留内部助手问题")
    page.locator("#assistant-close").click()
    page.reload()
    expect(page.locator(".completion-center h1")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.close()


def test_both_workbenches_share_login_and_assistant(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={"width":1440,"height":960})
    page.goto(base + "/workbench/replenishment")
    expect(page).to_have_url(base + "/login")
    login(page, base)
    page.get_by_role("link", name="补货工作台", exact=True).click()
    page.get_by_role("button", name="查询库存", exact=True).click()
    expect(page.get_by_test_id("inventory-results")).to_be_visible(timeout=30000)
    expect(page.locator("body")).not_to_contain_text("synthetic-test-password")
    page.locator("#assistant-launcher").click()
    expect(page.locator("#assistant-panel #assistant-form")).to_have_count(1)
    expect(page.locator("#support-context, #support-reference")).to_have_count(0)
    page.close()


def test_approval_panel_displays_its_frozen_plan_after_loading_another_sku(browser, web_app, seeded):
    import time
    from tests.integration.test_unified_graph import rp_request

    c, base = web_app
    aid = c.analyses.create(seeded.scope, rp_request(seeded, "SKU-G"), "panel-plan")["analysisId"]
    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)["state"] not in {"DEGRADED", "SUCCEEDED"}:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    proposal = c.proposals.create(seeded.scope, aid)
    page = browser.new_page()
    page.goto(base + "/login")
    page.locator("#username").fill("support-a")
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.goto(base + "/workbench/replenishment?view=sku")
    expect(page.locator("#replenishment-app h1:visible")).to_have_text("SKU-A", timeout=30000)
    page.get_by_placeholder("建议编号").fill(proposal["id"])
    page.get_by_role("button", name="读取建议", exact=True).click()
    pane = page.get_by_test_id("frozen-proposal")
    expect(pane).to_contain_text("SKU-G")
    expect(pane).to_contain_text(proposal["quantity"])
    expect(pane).to_contain_text(proposal["amount"] + " CNY")
    expect(pane).to_contain_text(proposal["supplierName"])
    expect(pane).to_contain_text(proposal["warehouseName"])
    expect(pane).not_to_contain_text("1360.00")
    expect(page.locator("#replenishment-app h1:visible")).to_have_text("SKU-A")
    page.close()


def test_approval_then_manual_erp_submit_creates_all_three_records(browser, web_app):
    from commerce_hub.modules.execution.adapters.actions.erp import ErpActionAdapter
    from commerce_hub.foundation.paths import ROOT
    from types import SimpleNamespace

    c, base = web_app
    c.settings = c.settings.model_copy(update={"rp_erp_write_enabled": True})
    posts = []

    class ERP:
        settings = SimpleNamespace(ERP_WRITE_ENABLED=True)

        async def aclose(self):
            pass

        async def post(self, url, body):
            posts.append((url, body))
            if url == "/api/v1/replenishment":
                return {"id": 321, **body}
            if url == "/api/v1/purchase-orders":
                return {"id": 123, **body}
            assert url == "/api/v1/workflows/purchase-orders/123/submit"
            return {"data": {"id": 123, "order_sn": posts[1][1]["order_sn"], "status_text": "待审核"}}

        async def get(self, url, params):
            assert url == "/api/v1/approvals"
            return {
                "items": [
                    {
                        "business_no": params["business_no"],
                        "request_no": "AP-E2E-123",
                        "business_type": "采购单",
                    }
                ]
            }

    c.erp_action_adapter = lambda: ErpActionAdapter(ERP())

    def login(context, username, password):
        page = context.new_page()
        page.goto(base + "/login")
        page.locator("#username").fill(username)
        page.locator("#password").fill(password)
        page.locator("button[type=submit]").click()
        expect(page).to_have_url(base + "/workbench")
        page.goto(base + "/workbench/replenishment?view=sku")
        return page

    analyst = browser.new_context(viewport={"width": 1440, "height": 1100})
    page = login(analyst, "support-a", "synthetic-test-password")
    expect(page.get_by_text("演示数据（fixture）", exact=False).first).to_be_visible(timeout=30000)
    expect(page.get_by_role("button", name="生成补货建议", exact=True)).to_be_enabled(timeout=30000)
    page.get_by_placeholder("供应商全称").fill("平台确认供应商")
    page.get_by_placeholder("ERP 仓库名称").fill("平台确认入库仓")
    page.locator('#replenishment-app input[type="date"]').fill("2026-11-30")
    page.get_by_placeholder("ERP 业务人员账号").fill("test-buyer")
    for label in ("税率", "运费", "其他费用"):
        page.get_by_role("spinbutton", name=label, exact=True).fill("0")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/proposals")
    ) as response:
        page.get_by_role("button", name="生成补货建议", exact=True).click()
    proposal = response.value.json()
    expect(page.get_by_test_id("frozen-proposal")).to_contain_text("平台确认入库仓")
    expect(page.get_by_role("button", name="提交 ERP", exact=True)).to_be_disabled()
    assert not posts

    approver_context = browser.new_context()
    approver_page = login(approver_context, "support-approver", "synthetic-approver-password")
    approver_page.get_by_placeholder("建议编号").fill(proposal["id"])
    approver_page.get_by_role("button", name="读取建议", exact=True).click()
    expect(approver_page.get_by_test_id("frozen-proposal")).to_contain_text("待审批")
    approver_page.get_by_role("button", name="审批通过", exact=True).click()
    expect(approver_page.get_by_test_id("frozen-proposal")).to_contain_text("已审批")
    assert not posts  # Platform approval alone must never send to ERP.

    page.get_by_placeholder("建议编号").fill(proposal["id"])
    page.get_by_role("button", name="读取建议", exact=True).click()
    expect(page.get_by_role("button", name="提交 ERP", exact=True)).to_be_enabled()
    page.get_by_role("button", name="提交 ERP", exact=True).click()
    expect(page.locator(".receipt")).to_contain_text("已完成")
    expect(page.locator(".receipt")).to_contain_text("AP-E2E-123")
    expect(page.locator(".receipt")).to_contain_text("RPA-PLAN-" + proposal["id"] + "-v1")
    assert len(posts) == 3
    assert posts[0][1]["suggested_qty"] == int(proposal["quantity"])
    assert posts[1][1]["source_plan_no"] == posts[0][1]["recommendation_no"]
    assert posts[1][1]["supplier_name"] == "平台确认供应商"
    assert posts[1][1]["warehouse_name"] == "平台确认入库仓"
    assert posts[1][1]["planned_arrival"] == "2026-11-30"
    page.reload()
    expect(page.locator("#replenishment-app h1:visible")).to_have_text("SKU-A", timeout=30000)
    page.get_by_placeholder("建议编号").fill(proposal["id"])
    page.get_by_role("button", name="读取建议", exact=True).click()
    expect(page.locator(".receipt")).to_contain_text("AP-E2E-123")
    expect(page.get_by_role("button", name="提交 ERP", exact=True)).to_be_disabled()
    assert len(posts) == 3
    expect(page.locator("#replenishment-app h1:visible")).to_have_text("SKU-A", timeout=30000)
    page.screenshot(path=str(ROOT / "var/erp-submit-review-20261114/approval-submit.png"), full_page=True)
    approver_context.close()
    analyst.close()


def test_missing_replenishment_inputs_are_blank_and_require_manual_completion(browser, web_app):
    from commerce_hub.foundation.paths import ROOT
    from commerce_hub.modules.integrations.adapters.replenishment.erp_snapshot_reader import ErpSnapshotReader
    from commerce_hub.modules.integrations.replenishment_capture import capture

    c, base = web_app
    scope = c.auth.resolve_scope(c.auth.login("support-a", "synthetic-test-password").token)
    # Test source publication only; every ERP read is a local stub and there are no ERP writes.
    import asyncio
    from tests.replenishment.test_erp_snapshot_reader import StubClient

    class Missing(StubClient):
        async def products(self, sku):
            return {**await super().products(sku), "pack": None, "lead_days": None, "warehouse": "测试仓"}

        async def replenishment(self, sku):
            return {}

        async def open_purchases(self, *args, **kwargs):
            return {"pending_qty": None}

    c.settings = c.settings.model_copy(update={"replenishment_source_mode": "erp-readonly", "rp_erp_skus": "SKU-A"})
    # Container services keep their original settings reference.
    for service in (c.analyses, c.snapshots, c.origin):
        service.settings = c.settings
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(lambda: asyncio.run(capture(c, scope, ErpSnapshotReader(Missing(), ("SKU-A",), "2026-09-30")))).result()
    page = browser.new_page(viewport={"width": 1440, "height": 1100})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    events = []
    page.on("request", lambda req: events.append(req.method + " " + req.url) if req.method == "POST" else None)
    page.goto(base + "/login")
    page.locator("#username").fill("support-a")
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.goto(base + "/workbench/replenishment?view=sku")
    pane = page.get_by_test_id("input-completion")
    expect(pane).to_be_visible(timeout=30000)
    expect(page.get_by_role("button", name="生成补货建议", exact=True)).to_be_disabled()
    submit = page.get_by_role("button", name="保存补录并重新计算", exact=True)
    expect(submit).to_be_disabled()
    for key in ("pack", "dailyDemand", "safetyDays", "existingSupply", "leadDays"):
        expect(page.locator("#manual-" + key)).to_have_value("")
    for key, value in {"pack": "24", "dailyDemand": "10", "safetyDays": "7", "existingSupply": "0", "leadDays": "14"}.items():
        page.locator("#manual-" + key).fill(value)
    expect(submit).to_be_disabled()
    page.locator("#manual-reason").fill("采购确认交期与箱规，销量按近三十天统计，已核对无在途")
    try:
        expect(submit).to_be_enabled()
    except AssertionError:
        raise AssertionError({"errors": errors, "events": events, "dom": page.locator(".center").inner_html()[:8000]})
    page.locator("#manual-pack").fill("0")
    expect(submit).to_be_disabled()
    page.locator("#manual-pack").fill("24")
    page.screenshot(path=str(ROOT / "var/erp-submit-review-20261114/manual-inputs-missing.png"), full_page=True)
    submit.click()
    expect(pane).to_contain_text("本次人工补录记录", timeout=30000)
    expect(pane).to_contain_text("0 件")
    expect(page.get_by_role("button", name="生成补货建议", exact=True)).to_be_enabled()
    page.locator('#replenishment-app input[type="date"]').fill("2026-11-30")
    page.get_by_placeholder("ERP 业务人员账号").fill("test-buyer")
    for label in ("税率", "运费", "其他费用"):
        page.get_by_role("spinbutton", name=label, exact=True).fill("0")
    page.get_by_role("button", name="生成补货建议", exact=True).click()
    frozen = page.get_by_test_id("frozen-proposal")
    expect(frozen).to_contain_text("审批包含以下人工补录数据")
    expect(frozen).to_contain_text("144")
    expect(frozen).to_contain_text("采购确认交期与箱规")
    expect(page.get_by_role("button", name="提交 ERP", exact=True)).to_be_disabled()
    page.screenshot(path=str(ROOT / "var/erp-submit-review-20261114/manual-inputs-frozen.png"), full_page=True)
    page.close()
