from pathlib import Path
from playwright.sync_api import expect

from tests.integration.test_business_forms import forms_env  # noqa: F401

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/business_forms/receipt.pdf"


def test_uploaded_pdf_and_reextract_fill_visible_fields_without_erp_submission(browser, web_app, forms_env, monkeypatch):  # noqa: F811
    c, base = web_app
    c.business_form_gateway_factory = forms_env.c.business_form_gateway_factory
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations
    monkeypatch.setattr(operations, "load_operations_profile", lambda: {
        "tenantId": forms_env.x.scope.tenant_id, "environment": forms_env.x.scope.environment,
        "stores": [{"localStoreId": "SA", "store_name": "授权店铺"}],
    })
    page = browser.new_page(viewport={"width": 1440, "height": 1100})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/v1/business-forms/freight-rules?*", lambda route: route.fulfill(json={"items": []}))
    page.goto(base + "/login")
    page.locator("#username").fill("support-a")
    page.locator("#password").fill("synthetic-test-password")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(base + "/workbench")
    page.goto(base + "/workbench/business-forms")
    expect(page.locator("#form-extract")).to_be_enabled()
    page.locator("#form-source-resource").select_option("purchase-orders")
    page.locator("#form-source-id").fill("7")
    page.locator("#form-file").set_input_files(FIXTURE)
    page.locator("#form-extract").click()
    expect(page.locator("#form-state")).to_have_text("待审批", timeout=30000)
    expect(page.locator('[data-field="warehouse_name"]')).to_have_value("深圳中心仓")
    expect(page.locator('[data-field="receipt_no"]')).to_have_value("TEST-RCV-20261118-001")
    expect(page.locator('[data-field="type"]')).to_have_value("0")
    expect(page.locator('[data-field="freight"]')).to_have_value("0")
    expect(page.locator("#form-lines tbody tr")).to_have_count(3)
    assert page.locator('#form-source-text').input_value() == ""
    assert "当前无法自动读取扫描内容" not in page.locator("#form-warnings").inner_text()
    expect(page.locator("#form-reextract")).to_be_enabled()
    page.locator("#form-reextract").click()
    expect(page.locator("#form-detail-meta")).to_contain_text("第 2 版", timeout=30000)
    expect(page.locator("#form-state")).to_have_text("待审批")
    assert forms_env.state["writes"] == [] and not errors
    page.close()
