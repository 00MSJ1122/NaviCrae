from playwright.sync_api import expect

from tests.e2e.test_inventory_explorer import login


def test_manual_refresh_updates_shared_time_across_open_pages_and_keeps_inventory_folded(browser, web_app):
    c, base = web_app
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    login(page, base)
    page.goto(base + '/workbench/replenishment')
    expect(page.get_by_test_id('inventory-results')).to_be_visible()
    page.get_by_role('link', name='数据补录中心', exact=True).click()
    expect(page.locator('.completion-center footer')).to_be_visible()
    page.get_by_role('link', name='工作台概览', exact=True).click()
    page.wait_for_function('() => Boolean(window.hubSnapshots?.current)')
    page.locator('#hub-refresh').click()
    expect(page.locator('#hub-refresh')).to_be_disabled()
    expect(page.locator('#hub-refresh')).to_have_text('刷新中…')
    page.wait_for_function("() => window.hubSnapshots.current?.state === 'PENDING' || window.hubSnapshots.current?.state === 'SUCCEEDED'")
    page.evaluate('() => window.hubSnapshots.check()')
    expect(page.locator('#hub-overview-time')).to_contain_text('更新于 ', timeout=30000)
    expect(page.locator('#hub-refresh')).to_be_enabled()
    expected = page.locator('#hub-overview-time').inner_text().removeprefix('更新于 ')
    page.get_by_role('link', name='产品库存查询', exact=True).click()
    expect(page.get_by_test_id('inventory-results')).to_be_visible()
    expect(page.locator('.inventory-explorer .heading-right small')).to_have_text('数据更新于 ' + expected)
    expect(page.locator('.inventory-tree details[open]')).to_have_count(0)
    page.get_by_role('link', name='数据补录中心', exact=True).click()
    expect(page.locator('.completion-center .collection-time strong')).to_have_text(expected)
    page.reload()
    expect(page.locator('.completion-center .collection-time strong')).to_have_text(expected)
    assert not errors
    page.close()


def test_background_refresh_notifies_another_tab_and_errors_keep_the_last_timestamp(browser, web_app):
    c, base = web_app
    context = browser.new_context()
    page = context.new_page()
    login(page, base)
    page.wait_for_function('() => Boolean(window.hubSnapshots?.current)')
    token=next(cookie['value'] for cookie in page.context.cookies() if cookie['name']=='hub_session')
    c.workspace_refresh.request(c.auth.resolve_scope(token))
    page.wait_for_function("() => Boolean(window.hubSnapshots.current?.completedAt)", timeout=20000)
    before = page.evaluate('() => window.hubSnapshots.current.completedAt')
    other = page.context.new_page()
    other.goto(base + '/workbench/replenishment')
    expect(other.get_by_test_id('inventory-results')).to_be_visible()
    other.wait_for_function('() => Boolean(window.hubSnapshots?.current?.completedAt)')
    scope = c.workspace_refresh.owner_scope(c.auth.resolve_scope(token))
    c.workspace_refresh.request(scope)
    job = c.workspace_refresh.claim(scope)
    c.workspace_refresh.finish(job, scope, 'ERP_TRANSPORT_UNAVAILABLE')
    page.evaluate('() => window.hubSnapshots.check()')
    expect(page.locator('#hub-overview-time')).to_contain_text('刷新未完成')
    assert page.evaluate('() => window.hubSnapshots.current.completedAt') == before
    assert other.evaluate('() => window.hubSnapshots.current.completedAt') == before
    assert page.locator('#hub-refresh').is_enabled()
    c.workspace_refresh.request(scope)
    page.evaluate('() => window.hubSnapshots.check()')
    page.wait_for_function('(before) => window.hubSnapshots.current?.completedAt !== before', arg=before, timeout=30000)
    other.wait_for_function('(before) => window.hubSnapshots.current?.completedAt !== before', arg=before, timeout=30000)
    assert other.evaluate('() => window.hubSnapshots.current.completedAt') == page.evaluate('() => window.hubSnapshots.current.completedAt')
    other.close()
    page.close()
    context.close()


def test_refresh_preserves_open_completion_and_problem_handling_drafts(browser, web_app, seeded):
    from tests.integration.test_operations_runtime import publish_demo

    c, base = web_app
    publish_demo(c, seeded.scope)
    context = browser.new_context(viewport={'width': 1440, 'height': 1000})
    overview = context.new_page()
    login(overview, base)
    overview.wait_for_function('() => Boolean(window.hubSnapshots?.current)')
    completion = context.new_page()
    completion.goto(base + '/workbench/replenishment?view=data')
    item = completion.locator('tr.item').filter(has_text='TEE-R-L').first
    item.get_by_role('button', name='操作', exact=False).click()
    draft = '已联系供应商，等待核实采购成本'
    completion.locator('#manual-reason').fill(draft)

    operations = context.new_page()
    operations.goto(base + '/workbench/operations?agent=supply')
    expect(operations.locator('#ops-result')).to_be_visible(timeout=30000)
    operations.locator('#ops-records tr button').first.click()
    note = '已安排仓库核对实收数量'
    operations.locator('#ops-handling-note').fill(note)

    overview.locator('#hub-refresh').click()
    overview.wait_for_function("() => Boolean(window.hubSnapshots.current?.completedAt)", timeout=30000)
    completion.wait_for_function("() => Boolean(window.hubSnapshots.current?.completedAt)", timeout=30000)
    operations.wait_for_function("() => Boolean(window.hubSnapshots.current?.completedAt)", timeout=30000)
    expect(completion.get_by_role('dialog', name='补齐记录数据')).to_be_visible()
    expect(completion.locator('#manual-reason')).to_have_value(draft)
    expect(operations.locator('#ops-handling')).to_be_visible()
    expect(operations.locator('#ops-handling-note')).to_have_value(note)
    expect(completion.locator('.completion-center')).to_contain_text('已保留正在填写的内容')
    expect(operations.locator('#ops-status')).to_contain_text('已保留当前填写内容')

    with completion.expect_response(lambda r: '/inventory/completion-center' in r.url):
        completion.get_by_role('dialog', name='补齐记录数据').get_by_role('button', name='关闭', exact=True).click()
    expect(item).to_be_visible()
    with operations.expect_response(lambda r: r.url.endswith('/operations/snapshots')):
        operations.locator('#ops-handling-close').click()
    expect(operations.locator('#ops-result')).to_be_visible(timeout=30000)
    context.close()


def test_background_refresh_keeps_open_approval_and_requires_review(browser, web_app, seeded, monkeypatch):
    import copy
    import time

    from commerce_hub.infrastructure.mysql import Actor, ReplenishmentProposal, ReplenishmentExecution
    from commerce_hub.modules.integrations import inventory
    from tests.integration.test_replenishment_data_quality import scoped_request

    c, base = web_app
    with c.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).roles = ['ADMIN']
    bundle = inventory.fixture_bundle(seeded.scope, ['SA'])
    bundle['resources']['arrivals']['records'][2]['eta'] = '2026-11-12T00:00:00+08:00'
    monkeypatch.setattr(inventory, 'fixture_bundle', lambda scope, ids: copy.deepcopy(bundle))
    aid = c.analyses.create(seeded.scope, scoped_request(c, bundle, inventory.bundle_version(bundle, [])), 'refresh-approval')['analysisId']
    deadline = time.monotonic() + 30
    while c.analyses.status(seeded.scope, aid)['state'] not in {'SUCCEEDED', 'DEGRADED'}:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    proposal = c.proposals.create(seeded.scope, aid)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    login(page, base)
    page.goto(base + '/workbench/replenishment?view=sku')
    row = page.get_by_test_id('replenishment-row').filter(has_text='待审批').first
    row.locator('button.handle').click()
    dialog = page.locator('.handling-dialog')
    expect(dialog.get_by_role('button', name='审批通过', exact=True)).to_be_enabled()
    page.wait_for_function('() => Boolean(window.hubSnapshots?.current)')
    c.workspace_refresh.request(seeded.scope)
    page.evaluate('() => window.hubSnapshots.check()')
    page.wait_for_function('() => Boolean(window.hubSnapshots.current?.completedAt)', timeout=30000)
    expect(dialog).to_be_visible()
    expect(dialog.get_by_test_id('frozen-proposal')).to_contain_text(proposal['supplierName'])
    expect(dialog.get_by_role('button', name='审批通过', exact=True)).to_be_disabled()
    expect(dialog.get_by_role('button', name='按最新库存重新测算', exact=True)).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith('/replenishment/scan')):
        dialog.get_by_role('button', name='关闭', exact=True).click()
    expect(row).to_be_visible()
    with c.db.uow() as session:
        assert session.get(ReplenishmentProposal, proposal['id']).state == 'PENDING_APPROVAL'
        assert session.get(ReplenishmentExecution, proposal['id']) is None
    page.close()
