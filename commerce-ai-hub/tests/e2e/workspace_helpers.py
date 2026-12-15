def open_context(page):
    page.wait_for_function("() => Boolean(window.hubAssistant)")
    page.evaluate("() => window.hubAssistant.open()")


def pick(page, selector, *values):
    """Select values through the same searchable checkbox menu a desktop user sees."""
    page.locator(selector).click()
    menu = page.locator(selector).locator('..').locator('.picker-menu')
    menu.get_by_role('button', name='清除选择', exact=True).click()
    for value in values:
        menu.locator(f'input[type="checkbox"][value="{value}"]').check()
    page.locator(selector).click()


def advanced(page):
    from playwright.sync_api import expect

    button = page.get_by_role('button', name='更多设置', exact=False)
    expect(button).to_be_visible()
    button.click()
