from concurrent.futures import ThreadPoolExecutor
from playwright.sync_api import expect

from commerce_hub.infrastructure.mysql import Actor
from tests.integration.test_business_forms import forms_env, create_receipt  # noqa: F401


def test_admin_business_form_buttons_approve_own_and_submit_mock_erp(browser, web_app, forms_env, monkeypatch):  # noqa: F811
    c, base = web_app
    c.settings = c.settings.model_copy(update={"business_forms_erp_write_enabled": True})
    c.business_form_gateway_factory = forms_env.c.business_form_gateway_factory
    with c.db.uow() as session:
        actor = session.get(Actor, forms_env.x.scope.actor_id)
        actor.username, actor.roles = "admin", ["ADMIN"]
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations

    monkeypatch.setattr(operations, "load_operations_profile", lambda: {
        "tenantId": forms_env.x.scope.tenant_id, "environment": forms_env.x.scope.environment,
        "stores": [{"localStoreId": "SA", "store_name": "授权店铺"}],
    })
    with ThreadPoolExecutor(max_workers=1) as executor:
        form = executor.submit(create_receipt, forms_env).result(timeout=10)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/v1/business-forms/freight-rules?*", lambda route: route.fulfill(json={"items": []}))
    page.goto(base + "/login")
    page.locator("#username").fill("admin")
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.goto(base + "/workbench/business-forms")
    page.locator("#forms-list .form-list-item").filter(has_text=form["id"]).click()
    expect(page.locator("#form-save")).to_be_enabled()
    expect(page.locator("#form-approve")).to_be_enabled()
    expect(page.locator("#form-reject")).to_be_enabled()
    expect(page.locator("#form-action-hint")).to_contain_text("管理员可核对后直接审批")
    page.locator("#form-approve").click()
    expect(page.locator("#form-state")).to_have_text("待提交 ERP")
    assert forms_env.state["writes"] == []
    expect(page.locator("#form-execute")).to_be_enabled()
    page.locator("#form-execute").click()
    expect(page.locator("#form-state")).to_have_text("ERP 单据已生成")
    expect(page.locator("#form-execute")).to_be_disabled()
    assert len(forms_env.state["writes"]) == 1
    assert errors == []
    page.close()
