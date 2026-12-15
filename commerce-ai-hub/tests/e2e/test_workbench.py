from playwright.sync_api import expect
from sqlalchemy import select, func
from commerce_hub.infrastructure.mysql import AnalysisRun
from tests.e2e.test_assistant import login, ask


def test_actual_result_evidence_refresh_and_logout(browser, web_app):
    c, base = web_app
    page = browser.new_page(viewport={'width':1440,'height':1000})
    login(page, base)
    reply = ask(page, 'SYNTHETIC_MARKET US SYN_DEVICE 这个商品怎么保养？')
    expect(reply.locator('[data-evidence-id]').first).to_be_visible(timeout=20000)
    reply.locator('[data-evidence-id]').first.click()
    expect(page.locator('#source-dialog')).to_be_visible()
    expect(page.locator('#source-text')).not_to_be_empty()
    page.keyboard.press('Escape')
    assert page.url == base+'/workbench'
    page.reload()
    page.locator('#assistant-launcher').click()
    expect(page.locator('[data-evidence-id]').first).to_be_visible(timeout=20000)
    with c.db.uow() as s:
        assert s.scalar(select(func.count()).select_from(AnalysisRun)) == 1
    page.locator('#logout').click()
    expect(page).to_have_url(base+'/login')
    login(page,base,'support-b')
    expect(page.locator('.assistant-message')).to_have_count(0)
    page.close()


def test_desktop_layout_has_no_horizontal_overflow(browser, web_app):
    _, base=web_app
    page=browser.new_page(viewport={'width':1280,'height':900})
    login(page,base)
    ask(page,'我想了解一笔订单的退货条件')
    expect(page.locator('.assistant-answer')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+2')
    expect(page.locator('#assistant-submit')).to_be_visible()
    page.close()


def test_lost_response_retry_reuses_original_analysis(browser, web_app):
    c,base=web_app
    page=browser.new_page()
    login(page,base)
    sent=[]
    def intercept(route):
        sent.append((route.request.post_data,route.request.headers['idempotency-key']))
        if len(sent)==1:
            assert route.fetch().status == 200
            route.abort('failed')
        else: route.continue_()
    page.route('**/assistant/ask',intercept)
    expect(ask(page,'SYNTHETIC_MARKET US SYN_DEVICE 怎么保养？')).to_contain_text('重试')
    page.locator('#assistant-submit').click()
    expect(page.locator('[data-evidence-id]').first).to_be_visible(timeout=20000)
    assert len(sent)==2 and sent[0]==sent[1]
    with c.db.uow() as s:
        assert s.scalar(select(func.count()).select_from(AnalysisRun)) == 1
    page.close()


def test_source_html_is_inert(browser, web_app):
    _,base=web_app
    page=browser.new_page()
    login(page,base)
    page.route('**/assistant/ask',lambda route:route.fulfill(json={
        'requestId':'01A00000000000000000000000','status':'ANSWERED','route':'DOCUMENT_QA','answer':'查询完成',
        'evidence':[{'title':'业务资料','url':'/assistant/documents/evidence/example'}]}))
    page.route('**/assistant/documents/evidence/example',lambda route:route.fulfill(json={
        'title':'业务资料','text':'保养说明：<img src=x onerror="window.__sourceXss=1">'}))
    ask(page,'保养说明')
    page.locator('.assistant-sources summary').click()
    page.locator('.assistant-source button').click()
    expect(page.locator('#source-text')).to_contain_text('<img')
    assert page.locator('#source-text img').count()==0
    assert page.evaluate('window.__sourceXss') is None
    page.close()
