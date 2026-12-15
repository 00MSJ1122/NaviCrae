from playwright.sync_api import expect
from tests.e2e.test_assistant import login, ask


def test_erp_assistant_needs_no_precision_form_or_business_selector(browser, web_app):
    c,base=web_app
    object.__setattr__(c.settings,'source_mode','erp-readonly')
    page=browser.new_page(viewport={'width':1440,'height':900})
    login(page,base)
    assert page.locator('#analysis-form, #support-context, #support-reference, [data-assistant-example], #assistant-store').count()==0
    reply=ask(page,'我想查一款商品的库存')
    expect(reply).to_contain_text('哪款商品')
    expect(page.locator('#assistant-submit')).to_be_enabled()
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.close()
