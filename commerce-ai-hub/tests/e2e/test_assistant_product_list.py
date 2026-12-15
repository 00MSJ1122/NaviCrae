from playwright.sync_api import expect

from tests.e2e.test_assistant import login, ask


def test_complete_directory_pages_and_restores_after_reload(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    login(page, base)
    expect(ask(page, '我想查库存')).to_contain_text('哪款商品')
    reply = ask(page, '把所有商品列出来，每页 2 条')
    expect(reply.locator('.assistant-product')).to_have_count(2)
    expect(reply).to_contain_text('共 4 个商品规格')
    first = reply.locator('.assistant-product-spec').all_text_contents()
    reply.get_by_role('button', name='下一页', exact=True).click()
    expect(page.locator('#assistant-submit')).to_be_enabled(timeout=20000)
    second = page.locator('.assistant-message-assistant').last
    expect(second.locator('.assistant-product')).to_have_count(2)
    expect(second.get_by_role('navigation', name='全部商品分页')).to_contain_text('第 2 / 2 页')
    assert set(first).isdisjoint(second.locator('.assistant-product-spec').all_text_contents())
    expect(second.get_by_role('button', name='下一页', exact=True)).to_be_disabled()
    second.get_by_role('button', name='上一页', exact=True).click()
    expect(page.locator('#assistant-submit')).to_be_enabled(timeout=20000)
    back = page.locator('.assistant-message-assistant').last
    assert back.locator('.assistant-product-spec').all_text_contents() == first
    page.reload()
    page.locator('#assistant-launcher').click()
    restored = page.locator('.assistant-message-assistant').last
    expect(restored.locator('.assistant-product')).to_have_count(2)
    expect(restored.get_by_role('button', name='下一页', exact=True)).to_be_enabled()
    page.close()


def test_all_inventory_cards_preserve_counts_on_page_size_change(browser, web_app):
    _, base = web_app
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    login(page, base)
    reply = ask(page, '所有商品库存，每页 2 条')
    expect(reply.locator('.assistant-product')).to_have_count(2)
    expect(reply).to_contain_text('可售')
    total_text = reply.locator('.assistant-answer').inner_text().split('现显示')[0]
    reply.get_by_role('combobox', name='每页条数', exact=True).first.select_option('5')
    expect(page.locator('#assistant-submit')).to_be_enabled(timeout=20000)
    changed = page.locator('.assistant-message-assistant').last
    expect(changed.locator('.assistant-product')).to_have_count(5)
    assert changed.locator('.assistant-answer').inner_text().startswith(total_text)
    expect(changed.get_by_role('navigation', name='全部商品分页')).to_contain_text('第 1 / 1 页')
    expect(ask(page, 'SKU TEE-R-M 库存多少')).to_contain_text('TEE-R-M')
    expect(page.locator('.assistant-message-assistant').last.locator('.assistant-product')).to_have_count(0)
    page.close()
