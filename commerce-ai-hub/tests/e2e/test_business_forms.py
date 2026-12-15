import json
from pathlib import Path
from types import SimpleNamespace
from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[2]


def main():
    from commerce_hub.modules.collaboration.application.form_catalog import CATALOG
    writes = []
    form = {
        'id': 'LOCAL-UI-ACCEPTANCE', 'businessType':'INBOUND_ORDER','label':'签收入库单','effect':CATALOG['INBOUND_ORDER']['effect'],
        'state':'NEEDS_COMPLETION','revision':1,'storeIds':['ERP_S1','ERP_S2'],'createdBy':'DEMO_A','approvedBy':None,
        'capturedAt':'2026-11-14T12:00:00Z','provenance':{},'events':[],
        'issues':[{'label':'数量','reason':'未知，请人工补齐'}],
        'source':{'extraction':{'warnings':[]}},'execution':None,
        'values':{'receipt_no':'R-UI','warehouse_name':'仓库甲','type':0,'purchase_order_sn':'PO-7',
            'supplier_name':'供应商甲','freight':None,'item_list':[{'sku':'0012','quantity':None}]},
    }
    identity = SimpleNamespace(actor='DEMO_A', roles=['ANALYST','EXECUTOR'])
    def route_handler(route):
        request = route.request
        path = request.url.split('8015',1)[1]
        if path == '/auth/session':
            data = {'identity':{'actorId':identity.actor},'csrfToken':'local-ui-test'}
        elif path == '/api/v1/business-forms/catalog':
            data = {'types':[{'businessType':k,**v} for k,v in CATALOG.items()],
                'aliases':{},'roles':identity.roles,'stores':[{'id':'ERP_S1','name':'授权店铺'}],'writeEnabled':True}
        elif path == '/api/v1/business-forms':
            data = {'items':[form]}
        elif path == '/api/v1/business-forms/extract':
            data = form
        elif path.endswith('/approve'):
            assert request.post_data_json['revision'] == form['revision']
            assert writes == []
            form.update(state='APPROVED',approvedBy=identity.actor)
            data = form
        elif path.endswith('/execute'):
            writes.append(request.post_data_json)
            form.update(state='EXECUTED', execution={'state':'SUCCEEDED','erpNo':'BF-UI-1','erpStatus':'待入库'})
            data = form['execution']
        elif path.endswith('/LOCAL-UI-ACCEPTANCE'):
            if request.method == 'PUT':
                body = request.post_data_json
                form.update(values=body['values'],revision=form['revision']+1,state='PENDING_APPROVAL',issues=[])
            data = form
        else:
            raise AssertionError('Unexpected API call: '+path)
        route.fulfill(status=200,content_type='application/json',body=json.dumps(data,ensure_ascii=False))
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True,channel='msedge')
        context = browser.new_context(viewport={'width':1440,'height':1100})
        context.add_cookies(json.loads((ROOT/'var/runtime/forms-browser-auth.json').read_text())['cookies'])
        page = context.new_page()
        errors = []
        page.on('pageerror',lambda e: errors.append(str(e)))
        page.route('**/api/v1/business-forms**',route_handler)
        page.route('**/auth/session',route_handler)
        page.goto('http://127.0.0.1:8015/workbench/business-forms')
        page.locator('#forms-list button').first.click()
        quantity = page.locator('[data-field="item_list.0.quantity"]')
        assert quantity.input_value() == ''
        assert page.locator('[data-field="type"]').input_value() == '0'
        assert page.locator('#form-execute').is_disabled()
        quantity.fill('12')
        page.locator('#form-save').click()
        page.get_by_role('alert').filter(has_text='请填写补录或修改原因').wait_for()
        assert quantity.input_value() == '12'
        page.locator('#form-reason').fill('核对签收数量')
        page.locator('#form-save').click()
        page.locator('#form-state').filter(has_text='待审批').wait_for()
        assert page.locator('#form-execute').is_disabled() and writes == []
        identity.actor,identity.roles='DEMO_APPROVER',['APPROVER']
        page.reload()
        page.locator('#forms-list button').first.click()
        page.locator('#form-approve').click()
        page.locator('#form-state').filter(has_text='待提交 ERP').wait_for()
        assert writes == [] and page.locator('#form-execute').is_disabled()
        identity.actor,identity.roles='DEMO_A',['ANALYST','EXECUTOR']
        page.reload()
        page.locator('#forms-list button').first.click()
        page.locator('#form-execute').click()
        page.get_by_text('ERP 单号：BF-UI-1',exact=True).wait_for()
        assert len(writes) == 1 and page.locator('#form-execute').is_disabled()
        page.screenshot(path=str(ROOT/'var/runtime/business-forms-detail-1440.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':844})
        assert not page.evaluate('document.documentElement.scrollWidth>innerWidth')
        page.screenshot(path=str(ROOT/'var/runtime/business-forms-detail-mobile.png'),full_page=True)
        browser.close()
    assert errors == []
    result = {'unknownQuantityPreserved':True,'explicitZeroPreserved':True,'unsavedFieldsPreservedOnError':True,
        'approvalWrites':0,'manualSubmitWrites':1,'duplicateSubmitDisabled':True,'realErpBusinessWrites':0,
        'mockBoundary':'browser API intercepted; no ERP business call','errors':errors}
    (ROOT/'docs/delivery/business-forms-browser-flow-2026-11-14.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(result,ensure_ascii=False))


if __name__ == '__main__':
    main()
