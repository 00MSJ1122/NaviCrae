from playwright.sync_api import expect
from test_assistant import login
from tests.integration.test_knowledge_hybrid import prepared


def test_pc_hybrid_displays_actual_filename_and_protected_source(browser, web_app, seeded):
    c, base = web_app
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as pool:
        _, hybrid, _, _, _ = pool.submit(prepared, seeded).result()
    c.assistant.documents.hybrid_reader = hybrid
    page = browser.new_page(viewport={'width':1440,'height':1000})
    login(page, base)
    page.locator('#assistant-question').fill('员工年假')
    page.locator('#assistant-submit').click()
    expect(page.locator('.assistant-answer')).to_contain_text('员工年假')
    expect(page.locator('.assistant-answer')).not_to_contain_text('员工制度.md')
    page.locator('.assistant-sources summary').click()
    source = page.locator('.assistant-evidence button').first
    expect(source).to_contain_text('员工制度.md')
    source.click()
    expect(page.locator('#source-dialog')).to_be_visible()
    expect(page.locator('#source-meta')).to_contain_text('员工制度.md')
    expect(page.locator('#source-text')).to_contain_text('员工年假')
    page.keyboard.press('Escape')
    expect(page.locator('#source-dialog')).to_be_hidden()
    expect(page.locator('#assistant-panel')).to_be_visible()
    page.locator('#assistant-close').click()
    page.locator('#assistant-launcher').click()
    expect(page.locator('.assistant-answer')).to_contain_text('员工年假')
    expect(page.locator('.assistant-answer')).not_to_contain_text('员工制度.md')
    page.close()


def test_late_source_a_does_not_replace_reopened_source_b(browser, web_app):
    _, base = web_app
    page=browser.new_page()
    login(page,base)
    page.route('**/assistant/ask',lambda route:route.fulfill(json={
        'route':'DOCUMENT_QA','status':'ANSWERED','answer':'两条资料','usage':{},'evidence':[
            {'sourceFilename':name+'.md','text':name,'url':'/assistant/documents/evidence/'+name}
            for name in ['A','B']]}))
    page.evaluate("""() => {
      const original=window.fetch;window.sourceResolvers={};
      window.fetch=(url,options)=>String(url).startsWith('/assistant/documents/evidence/')?
        new Promise(resolve=>{window.sourceResolvers[url.split('/').pop()]=resolve;}):original(url,options);
      window.resolveSource=name=>window.sourceResolvers[name]({ok:true,json:async()=>({sourceFilename:name+'.md',text:name+' body',version:'1'})});
    }""")
    page.locator('#assistant-question').fill('报销流程')
    page.locator('#assistant-submit').click()
    page.locator('.assistant-sources summary').click()
    page.locator('.assistant-evidence button').nth(0).click()
    page.locator('#close-source').click()
    page.locator('.assistant-evidence button').nth(1).click()
    page.evaluate("window.resolveSource('B')")
    expect(page.locator('#source-text')).to_have_text('B body')
    page.evaluate("window.resolveSource('A')")
    expect(page.locator('#source-text')).to_have_text('B body')
    page.close()


def test_source_filename_is_text_and_external_source_url_is_not_followed(browser, web_app):
    _, base = web_app
    page = browser.new_page()
    login(page, base)
    page.route('**/assistant/ask',lambda route: route.fulfill(json={
        'route':'DOCUMENT_QA','status':'ANSWERED','answer':'建议稿，待确认。','usage':{},
        'facts':{'retrieval':{'mode':'BM25_ONLY','degradedReason':'KNOWLEDGE_EMBEDDING_UNAVAILABLE'}},
        'evidence':[{'title':'资料','sourceFilename':'<img src=x onerror=alert(1)>.md',
                     'reviewStatus':'DRAFT','version':'draft1','section':'报销','text':'原文',
                     'url':'https://outside.example/steal'}]}))
    page.locator('#assistant-question').fill('报销流程')
    page.locator('#assistant-submit').click()
    page.locator('.assistant-sources summary').click()
    expect(page.locator('.assistant-evidence')).to_contain_text('<img src=x onerror=alert(1)>.md')
    expect(page.locator('.assistant-evidence')).to_contain_text('建议稿')
    assert page.locator('.assistant-evidence img').count() == 0
    assert page.locator('.assistant-evidence button').count() == 0
    page.close()
