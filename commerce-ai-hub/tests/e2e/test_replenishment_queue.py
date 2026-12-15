import copy
import re
from playwright.sync_api import expect
from tests.e2e.test_inventory_explorer import login
from tests.integration.test_replenishment_data_quality import scoped_request
from commerce_hub.modules.integrations.inventory import fixture_bundle, bundle_version


def test_queue_autoscans_pages_opens_frozen_approval_and_preserves_navigation(
    browser, web_app, seeded, monkeypatch
):
    c, base = web_app
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    from commerce_hub.modules.integrations import inventory

    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    aid = c.analyses.create(seeded.scope, scoped_request(c, b, bundle_version(b, [])), "queue-ui")[
        "analysisId"
    ]
    import time

    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)["state"] not in {"DEGRADED", "SUCCEEDED"}:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    proposal = c.proposals.create(seeded.scope, aid)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors, writes = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    login(page, base)
    page.goto(base + "/workbench/replenishment?view=sku")
    expect(page.get_by_test_id("replenishment-row").first).to_be_visible(timeout=30000)
    expect(page.locator(".scan-summary")).to_contain_text("已扫描")
    expect(page.locator(".queue-results")).to_contain_text("待审批")
    rows = page.get_by_test_id("replenishment-row")
    assert rows.count() > 1
    assert rows.locator("button.handle").count() == rows.count()
    assert page.locator(".sku-list:visible").count() == 0
    rows.first.locator("button.handle").click()
    dialog = page.locator(".handling-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_test_id("frozen-proposal")).to_contain_text(proposal["supplierName"])
    expect(dialog.get_by_role("button", name="审批通过", exact=True)).to_be_disabled()
    expect(dialog.get_by_test_id("approval-block-reason")).to_contain_text("这条建议由当前账号创建")
    expect(dialog.get_by_role("button", name="切换审批账号", exact=True)).to_be_visible()
    expect(dialog.locator('[data-testid="rule-basis"]')).to_be_visible()
    expect(dialog.get_by_role("heading", name="补货分析", exact=True)).to_be_visible()
    expect(dialog.locator('[data-testid="rule-basis"]')).to_contain_text("最终建议补货")
    expect(dialog.locator('[data-testid="rule-basis"]')).to_contain_text("安全库存天数：本次扫描设置")
    assert dialog.locator(".formula").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    dialog.get_by_role("button", name="关闭", exact=True).click()
    expect(dialog).not_to_be_visible()
    # Direct analysis links remain usable and never change the saved proposal.
    page.goto(base + "/workbench/replenishment?analysisId=" + aid + "&proposalId=" + proposal["id"])
    expect(page.get_by_test_id("frozen-proposal")).to_contain_text(proposal["supplierName"])
    expect(page.locator(".scoped-detail-layout")).to_be_visible()
    page.get_by_role("link", name="补货清单与审批 →", exact=True).click()
    expect(rows.first).to_be_visible()
    if page.locator("#assistant-close").is_visible():
        page.locator("#assistant-close").click()
    page.locator("#queue-state").select_option("PENDING_APPROVAL")
    expect(page.locator(".queue-results")).not_to_be_visible()
    page.get_by_role("button", name="筛选", exact=True).click()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("待审批")
    page.reload()
    expect(rows.first).to_be_visible()
    expect(page.locator(".queue-results")).to_contain_text("待审批")
    assert not errors, errors
    assert not [url for url in writes if url.endswith(("/approve", "/execute", "/reconcile", "/proposals"))]
    page.close()


def test_separate_approver_reviews_and_approves_from_the_row_button(browser, web_app, seeded, monkeypatch):
    from commerce_hub.infrastructure.mysql import ReplenishmentProposal, ReplenishmentExecution

    c, base = web_app
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    from commerce_hub.modules.integrations import inventory

    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    aid = c.analyses.create(seeded.scope, scoped_request(c, b, bundle_version(b, [])), "queue-approve-ui")[
        "analysisId"
    ]
    import time

    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)["state"] not in {"DEGRADED", "SUCCEEDED"}:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    proposal = c.proposals.create(seeded.scope, aid)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.goto(base + "/login")
    page.locator("#username").fill("support-approver")
    page.locator("#password").fill("synthetic-approver-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.goto(base + "/workbench/replenishment?view=sku")
    row = page.get_by_test_id("replenishment-row").filter(has_text="待审批").first
    expect(row).to_be_visible(timeout=30000)
    row.locator("button.handle").click()
    dialog = page.locator(".handling-dialog")
    expect(dialog.get_by_test_id("frozen-proposal")).to_be_visible()
    expect(dialog.get_by_role("button", name="审批通过", exact=True)).to_be_enabled()
    dialog.get_by_role("button", name="审批通过", exact=True).click()
    expect(dialog.locator(".panel .state")).to_have_text("已审批")
    expect(dialog.get_by_role("button", name="提交 ERP", exact=True)).to_be_disabled()
    dialog.get_by_role("button", name="关闭", exact=True).click()
    expect(page.get_by_test_id("replenishment-row").filter(has_text="已审批")).to_have_count(1)
    page.reload()
    expect(page.get_by_test_id("replenishment-row").filter(has_text="已审批")).to_have_count(1)
    with c.db.uow() as s:
        assert s.get(ReplenishmentProposal, proposal["id"]).state == "APPROVED"
        assert s.get(ReplenishmentExecution, proposal["id"]) is None
    page.close()


def test_creator_switches_to_approver_and_returns_to_the_same_proposal(browser, web_app, seeded, monkeypatch):
    from commerce_hub.infrastructure.mysql import ReplenishmentProposal, ReplenishmentExecution
    import time

    c, base = web_app
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    from commerce_hub.modules.integrations import inventory

    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    aid = c.analyses.create(seeded.scope, scoped_request(c, b, bundle_version(b, [])), "queue-switch-ui")["analysisId"]
    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)["state"] not in {"DEGRADED", "SUCCEEDED"}:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    proposal = c.proposals.create(seeded.scope, aid)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors, writes = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    login(page, base)
    page.goto(base + "/workbench/replenishment?view=sku")
    row = page.get_by_test_id("replenishment-row").filter(has_text="待审批").first
    row.locator("button.handle").click()
    dialog = page.locator(".handling-dialog")
    expect(dialog.get_by_test_id("approval-block-reason")).to_contain_text("这条建议由当前账号创建")
    dialog.get_by_role("button", name="切换审批账号", exact=True).click()
    expect(page).to_have_url(re.compile(r"/login(?:\?next=.*)?$"))
    page.locator("#username").fill("support-approver")
    page.locator("#password").fill("synthetic-approver-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench/replenishment?proposalId=" + proposal["id"])
    expect(page.get_by_test_id("approval-block-reason")).to_have_count(0)
    expect(page.get_by_test_id("frozen-proposal")).to_contain_text(proposal["supplierName"])
    expect(page.get_by_role("button", name="审批通过", exact=True)).to_be_enabled()
    page.get_by_role("button", name="审批通过", exact=True).click()
    expect(page.locator(".panel .state")).to_have_text("已审批")
    expect(page.get_by_role("button", name="提交 ERP", exact=True)).to_be_disabled()
    page.reload()
    expect(page.locator(".panel .state")).to_have_text("已审批")
    expect(page.get_by_role("button", name="提交 ERP", exact=True)).to_be_disabled()
    assert not errors, errors
    assert not [url for url in writes if url.endswith(("/execute", "/reconcile"))]
    with c.db.uow() as s:
        assert s.get(ReplenishmentProposal, proposal["id"]).approver_id == "DEMO_APPROVER"
        assert s.get(ReplenishmentExecution, proposal["id"]) is None
    page.close()


def test_approval_login_return_rejects_external_redirects(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    page.goto(base + "/login?next=https%3A%2F%2Fexample.com%2Fworkbench%2Freplenishment")
    page.locator("#username").fill("support-a")
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.close()


def test_admin_approves_own_proposal_in_queue_and_direct_link(browser, web_app, seeded, monkeypatch):
    from commerce_hub.infrastructure.mysql import Actor, ReplenishmentProposal, ReplenishmentExecution
    import time

    c, base = web_app
    with c.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.username, actor.roles = "admin", ["ADMIN"]
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    from commerce_hub.modules.integrations import inventory

    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    aid = c.analyses.create(seeded.scope, scoped_request(c, b, bundle_version(b, [])), "admin-queue-ui")["analysisId"]
    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)["state"] not in {"DEGRADED", "SUCCEEDED"}:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    proposal = c.proposals.create(seeded.scope, aid)
    # A recapture changes only observation clocks; the saved approval stays usable.
    b["capturedAt"] = "2026-11-13T12:30:00+08:00"
    b["stockObservedAt"] = "2026-11-13T12:00:00+08:00"
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/login")
    page.locator("#username").fill("admin")
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.goto(base + "/workbench/replenishment?proposalId=" + proposal["id"])
    expect(page.get_by_role("button", name="审批通过", exact=True)).to_be_enabled()
    expect(page.get_by_role("button", name="切换审批账号", exact=True)).to_have_count(0)
    expect(page.get_by_test_id("frozen-proposal")).to_contain_text("管理员可直接审批")
    page.goto(base + "/workbench/replenishment?view=sku")
    row = page.get_by_test_id("replenishment-row").filter(has_text="待审批").first
    row.locator("button.handle").click()
    dialog = page.locator(".handling-dialog")
    expect(dialog.get_by_role("button", name="审批通过", exact=True)).to_be_enabled()
    expect(dialog.get_by_role("button", name="切换审批账号", exact=True)).to_have_count(0)
    dialog.get_by_role("button", name="审批通过", exact=True).click()
    expect(dialog.locator(".panel .state")).to_have_text("已审批")
    expect(dialog.get_by_role("button", name="提交 ERP", exact=True)).to_be_enabled()
    page.reload()
    expect(page.get_by_test_id("replenishment-row").filter(has_text="已审批")).to_have_count(1)
    with c.db.uow() as session:
        saved = session.get(ReplenishmentProposal, proposal["id"])
        assert saved.state == "APPROVED" and saved.approver_id == saved.creator_id == seeded.scope.actor_id
        assert session.get(ReplenishmentExecution, proposal["id"]) is None
    assert errors == []
    page.close()


def test_source_change_reanalysis_preserves_procurement_for_review(browser, web_app, seeded, monkeypatch):
    import time
    from commerce_hub.infrastructure.mysql import Actor, ReplenishmentProposal, ReplenishmentExecution

    c, base = web_app
    with c.db.uow() as session:
        actor = session.get(Actor, seeded.scope.actor_id)
        actor.username, actor.roles = "admin", ["ADMIN"]
    b = fixture_bundle(seeded.scope, ["SA"])
    b["resources"]["arrivals"]["records"][2]["eta"] = "2026-11-12T00:00:00+08:00"
    from commerce_hub.modules.integrations import inventory
    monkeypatch.setattr(inventory, "fixture_bundle", lambda scope, ids: copy.deepcopy(b))
    aid = c.analyses.create(seeded.scope, scoped_request(c, b, bundle_version(b, [])), "source-change-ui")["analysisId"]
    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)["state"] not in {"DEGRADED", "SUCCEEDED"}:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    procurement = {"plannedArrival": "2026-11-28", "purchaseUser": "ERP_BUYER", "taxRate": "0.13", "freight": "12.50", "otherFee": "0"}
    proposal = c.proposals.create(seeded.scope, aid, procurement)
    b["resources"]["inventory"]["records"][0]["available"] = "3"
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors, writes = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    page.goto(base + "/login")
    page.locator("#username").fill("admin")
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.goto(base + "/workbench/replenishment?analysisId=" + aid + "&proposalId=" + proposal["id"])
    expect(page.get_by_test_id("frozen-proposal")).to_be_visible()
    expect(page.get_by_role("button", name="审批通过", exact=True)).to_be_disabled()
    expect(page.get_by_role("button", name="按最新资料重新测算", exact=True)).to_be_visible()
    page.get_by_role("button", name="按最新资料重新测算", exact=True).click()
    expect(page.locator(".procurement-form")).to_be_visible(timeout=30000)
    expect(page.get_by_label("预计到货日", exact=True)).to_have_value("2026-11-28")
    expect(page.get_by_label("采购负责人", exact=True)).to_have_value("ERP_BUYER")
    expect(page.get_by_label("税率（%）", exact=True)).to_have_value("13")
    expect(page.get_by_label("运费", exact=True)).to_have_value("12.50")
    expect(page.get_by_label("其他费用", exact=True)).to_have_value("0")
    expect(page.locator(".panel")).to_contain_text("原建议保留供查阅")
    assert "analysisId=" in page.url and aid not in page.url and "proposalId=" not in page.url
    page.get_by_role("button", name="生成补货建议", exact=True).click()
    expect(page.get_by_test_id("frozen-proposal")).to_be_visible()
    expect(page).to_have_url(re.compile(r"analysisId=.*&proposalId="))
    refreshed_url = page.url
    page.reload()
    expect(page.get_by_test_id("frozen-proposal")).to_be_visible()
    expect(page.get_by_role("button", name="审批通过", exact=True)).to_be_enabled()
    assert page.url == refreshed_url
    # The direct proposal-only route must expose the same source guard before a click.
    page.goto(base + "/workbench/replenishment?proposalId=" + proposal["id"])
    expect(page.get_by_role("button", name="审批通过", exact=True)).to_be_disabled()
    expect(page.get_by_role("button", name="按最新资料重新测算", exact=True)).to_be_visible()
    b["resources"]["inventory"]["records"][0]["available"] = "4"
    page.goto(base + "/workbench/replenishment?view=sku")
    row = page.get_by_test_id("replenishment-row").filter(has_text=proposal["sku"]).filter(has_text="待审批").first
    row.locator("button.handle").click()
    dialog = page.locator(".handling-dialog")
    expect(dialog.get_by_role("button", name="审批通过", exact=True)).to_be_disabled()
    dialog.get_by_role("button", name="按最新库存重新测算", exact=True).click()
    expect(dialog.locator(".procurement-form")).to_be_visible(timeout=30000)
    expect(dialog.get_by_label("采购负责人", exact=True)).to_have_value("ERP_BUYER")
    expect(dialog.get_by_label("运费", exact=True)).to_have_value("12.50")
    # Explicit generation creates a new reviewable proposal and leaves the original intact.
    dialog.get_by_role("button", name="生成补货建议", exact=True).click()
    expect(dialog.get_by_test_id("frozen-proposal")).to_be_visible()
    expect(dialog.get_by_role("button", name="审批通过", exact=True)).to_be_enabled()
    with c.db.uow() as session:
        assert session.get(ReplenishmentProposal, proposal["id"]).state == "PENDING_APPROVAL"
        assert session.get(ReplenishmentExecution, proposal["id"]) is None
    assert not [url for url in writes if url.endswith(("/approve", "/execute", "/reconcile"))]
    assert errors == []
    page.close()
