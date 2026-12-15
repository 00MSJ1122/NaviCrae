from playwright.sync_api import expect
from tests.e2e.test_inventory_explorer import login as workbench_login


def login(page, base, user='support-a'):
    workbench_login(page, base, user)
    page.locator('#assistant-launcher').click()
    expect(page.locator('#assistant-panel')).to_be_visible()
    expect(page.locator('#assistant-submit')).to_be_enabled()


def ask(page, question):
    page.locator('#assistant-question').fill(question)
    page.locator('#assistant-submit').click()
    expect(page.locator('#assistant-submit')).to_be_enabled(timeout=20000)
    return page.locator('.assistant-message-assistant').last


def test_natural_question_pending_becomes_conversation_reply(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    reply = ask(page, 'SYNTHETIC_MARKET US SYN_DEVICE 这个商品怎么保养？')
    expect(reply.locator('[data-evidence-id]').first).to_be_visible(timeout=20000)
    reply.locator('[data-evidence-id]').first.click()
    expect(page.locator('#source-dialog')).to_be_visible()
    expect(page.locator('#source-text')).not_to_be_empty()
    page.keyboard.press('Escape')
    expect(page.locator('#source-dialog')).to_be_hidden()
    expect(page.locator('#assistant-panel')).to_be_visible()
    page.close()


def test_several_clarifications_and_followup_use_single_composer(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    expect(ask(page, '我想查库存')).to_contain_text('哪款商品')
    expect(ask(page, 'Tee')).to_contain_text('颜色、尺码')
    reply = ask(page, 'red')
    expect(reply).to_contain_text('TEE-R-M')
    expect(reply).to_contain_text('TEE-R-L')
    expect(reply).not_to_contain_text('TEE-B-M')
    expect(ask(page, 'M')).to_contain_text('TEE-R-M')
    expect(ask(page, '那在途还有多少？')).to_contain_text('TEE-R-M')
    expect(page.locator('.assistant-message-user')).to_have_count(5)
    expect(page.locator('.assistant-message-assistant')).to_have_count(5)
    assert page.locator('#assistant-store, [data-assistant-example], #support-context, #support-reference, #analysis-form, #knowledge-form').count() == 0
    page.close()


def test_history_survives_editing_navigation_close_and_reload(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={'width':1440,'height':1000})
    login(page, base)
    reply = ask(page, 'TEE-R-M 库存多少')
    expect(reply).to_contain_text('TEE-R-M')
    page.locator('#assistant-question').fill('那还有多少在途？')
    expect(reply).to_contain_text('TEE-R-M')
    page.locator('#assistant-close').click()
    page.get_by_role('link', name='数据补录中心', exact=True).click()
    page.locator('#assistant-launcher').click()
    expect(page.locator('#assistant-question')).to_have_value('那还有多少在途？')
    expect(reply).to_contain_text('TEE-R-M')
    page.reload()
    page.locator('#assistant-launcher').click()
    expect(page.locator('.assistant-message-user')).to_have_count(1)
    expect(page.locator('.assistant-message-assistant')).to_contain_text('TEE-R-M')
    expect(ask(page, '那还有多少在途？')).to_contain_text('TEE-R-M')
    page.close()


def test_new_conversation_clears_memory_and_pending_response(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    held = []
    def hold(route):
        held.append((route, route.fetch()))
        page.evaluate("document.body.dataset.responseHeld='true'")
    page.route('**/assistant/ask', hold)
    page.locator('#assistant-question').fill('这个商品怎么保养？')
    page.locator('#assistant-submit').click()
    expect(page.locator('body')).to_have_attribute('data-response-held','true')
    page.locator('#assistant-new').click()
    expect(page.locator('.assistant-message')).to_have_count(0)
    try: held[0][0].fulfill(response=held[0][1])
    except Exception: pass
    expect(page.locator('.assistant-message')).to_have_count(0)
    assert page.evaluate("sessionStorage.getItem('hub.assistant.conversation')") is None
    expect(page.locator('#assistant-submit')).to_be_enabled()
    page.close()


def test_network_retry_uses_same_request_and_does_not_duplicate_bubbles(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    expect(ask(page, 'Tee 库存多少')).to_contain_text('颜色、尺码')
    sent = []
    def fail(route):
        sent.append((route.request.post_data_json, route.request.headers['idempotency-key']))
        if len(sent) == 1:
            route.fetch()  # The server has completed even though the browser loses the response.
            route.abort('failed')
        else: route.continue_()
    page.route('**/assistant/ask', fail)
    expect(ask(page, 'TEE-R-M')).to_contain_text('重试')
    expect(page.locator('#assistant-question')).to_have_value('TEE-R-M')
    page.locator('#assistant-submit').click()
    expect(page.locator('.assistant-message-assistant').last).to_contain_text('TEE-R-M')
    assert len(sent) == 2 and sent[0] == sent[1]
    expect(page.locator('.assistant-message-user')).to_have_count(2)
    page.close()


def test_delayed_session_is_invalidated_by_new_conversation(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    page.evaluate('''() => {
      const original=window.fetch.bind(window); window.sentAssistant=[];
      window.fetch=(url,options={})=>{
        if(url==='/assistant/ask')window.sentAssistant.push(JSON.parse(options.body).question);
        if(url==='/auth/session'&&options.signal&&!window.heldSession)
          return new Promise(resolve=>{window.heldSession=()=>resolve(new Response(JSON.stringify({csrfToken:'old'}),{status:200}));});
        return original(url,options);
      };
    }''')
    page.locator('#assistant-question').fill('旧问题')
    page.locator('#assistant-submit').click()
    page.wait_for_function('() => Boolean(window.heldSession)')
    page.locator('#assistant-new').click()
    page.evaluate('window.heldSession()')
    expect(ask(page, '员工年假几天')).to_contain_text('公司资料')
    assert page.evaluate('window.sentAssistant') == ['员工年假几天']
    page.close()


def test_logout_clears_current_session_memory(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    expect(ask(page, '员工年假几天')).to_contain_text('公司资料')
    assert page.evaluate("sessionStorage.getItem('hub.assistant.conversation')")
    page.locator('#logout').click()
    expect(page).to_have_url(base+'/login')
    login(page, base, 'support-b')
    expect(page.locator('.assistant-message')).to_have_count(0)
    expect(page.locator('#assistant-question')).to_have_value('')
    assert page.evaluate("sessionStorage.getItem('hub.assistant.conversation')") is None
    page.close()


def test_panel_can_hide_during_request_and_preserve_draft(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={'width':1440,'height':900})
    login(page, base)
    held = []
    def hold(route):
        held.append((route,route.fetch()))
        page.evaluate("document.body.dataset.responseHeld='true'")
    page.route('**/assistant/ask', hold)
    page.locator('#assistant-question').fill('员工年假几天')
    page.locator('#assistant-submit').click()
    expect(page.locator('body')).to_have_attribute('data-response-held','true')
    page.locator('#assistant-question').fill('新的草稿')
    page.locator('#assistant-close').click()
    held[0][0].fulfill(response=held[0][1])
    page.locator('#assistant-launcher').click()
    expect(page.locator('.assistant-answer')).to_contain_text('公司资料')
    expect(page.locator('#assistant-question')).to_have_value('新的草稿')
    assert len(held) == 1
    page.keyboard.press('Escape')
    expect(page.locator('#assistant-panel')).to_be_hidden()
    page.close()


def test_desktop_panel_scroll_and_composer_remain_in_view(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={'width':1280,'height':720})
    login(page, base)
    expect(ask(page, '员工年假几天')).to_contain_text('公司资料')
    page.locator('.assistant-answer').evaluate("el=>el.textContent='很长的业务回答\\n'.repeat(100)")
    assert page.locator('.assistant-body').evaluate('el=>el.scrollHeight>el.clientHeight')
    box = page.locator('#assistant-panel').bounding_box()
    assert box and box['y']+box['height'] <= 720
    expect(page.locator('#assistant-submit')).to_be_visible()
    expect(page.locator('#assistant-close')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.close()


def test_source_and_candidates_are_paginated(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    page.route('**/assistant/ask', lambda route:route.fulfill(json={
      'requestId':'01A00000000000000000000000','route':'DOCUMENT_QA','status':'ANSWERED','answer':'查询完成',
      'evidence':[{'title':f'资料{n}','sourceFilename':f'业务资料{n:02}.md'} for n in range(12)]}))
    ask(page,'业务流程')
    page.locator('.assistant-sources summary').click()
    expect(page.locator('.assistant-source')).to_have_count(5)
    pager=page.get_by_role('navigation',name='回答依据分页',exact=True)
    pager.get_by_role('button',name='下一页').click()
    expect(page.locator('.assistant-evidence')).to_contain_text('业务资料05.md')
    page.locator('#assistant-question').fill('下一句草稿')
    expect(pager).to_contain_text('第 2 / 3 页')
    page.locator('#assistant-new').click()
    expect(pager).to_have_count(0)
    page.close()
