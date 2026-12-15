from playwright.sync_api import expect
from tests.e2e.test_assistant import login, ask


def test_other_tab_logout_clears_conversation_and_memory(browser, web_app):
    _,base=web_app
    context=browser.new_context()
    a=context.new_page();b=context.new_page()
    login(a,base)
    expect(ask(a,'TEE-R-M 库存多少')).to_contain_text('TEE-R-M')
    assert a.evaluate("sessionStorage.getItem('hub.assistant.conversation')")
    b.goto(base+'/workbench')
    expect(b.locator('#actor-label')).to_have_text('当前员工')
    b.locator('#logout').click()
    expect(a).to_have_url(base+'/login',timeout=10000)
    assert a.evaluate("sessionStorage.getItem('hub.assistant.conversation')") is None
    login(b,base,'support-b')
    a.goto(base+'/workbench')
    a.locator('#assistant-launcher').click()
    expect(a.locator('.assistant-message')).to_have_count(0)
    context.close()


def test_new_conversation_clears_results_and_sources(browser, web_app):
    _,base=web_app
    page=browser.new_page()
    login(page,base)
    reply=ask(page,'SYNTHETIC_MARKET US SYN_DEVICE 怎么保养？')
    expect(reply.locator('[data-evidence-id]').first).to_be_visible(timeout=20000)
    page.locator('#assistant-new').click()
    expect(page.locator('.assistant-message')).to_have_count(0)
    expect(page.locator('#support-result')).to_be_hidden()
    assert page.evaluate("sessionStorage.getItem('cx.lastAnalysisId')") is None
    page.close()
