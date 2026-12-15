import asyncio
import copy
from contextlib import asynccontextmanager
from types import SimpleNamespace
import httpx
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.contracts.business_forms import ExtractFormBody, EditFormBody, FormDecisionBody
from commerce_hub.entrypoints.api.app import create_app
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import hash_password
from commerce_hub.infrastructure.mysql import Actor


@pytest.fixture
def forms_env(seeded):
    x = seeded
    with x.db.uow() as s:
        s.add(Actor(id="FORM_APPROVER", username="form-approver", password_hash=hash_password("form-approver-password"),
            tenant_id="DEMO_TA", environment="sandbox", store_ids=["SA"], roles=["APPROVER"], auth_epoch=1, enabled=True))
    c = Container(x.settings.model_copy(update={"business_forms_erp_write_enabled": True}), x.db, x.store)
    approver = c.auth.resolve_scope(c.auth.login("form-approver", "form-approver-password").token)
    state = {"writes": [], "rows": {}, "preflightFail": None, "next": 100, "loseReply": False, "batchFail": False}
    purchase = {"id":7,"tenant_id":1,"order_sn":"PO-7","warehouse_name":"仓库甲","supplier_name":"供应商甲",
        "status_text":"待到货","pending_qty":30,"item_list":[{"sku":"0012","quantity":30,"pending_qty":30}]}

    class ERP:
        store_ids=["SA"]
        store={"store_name":"授权店铺"}
        mapping_hash="form-test-mapping"

        async def authorize(self):
            pass

        async def source(self, resource, identifier):
            if resource == "purchase-orders" and identifier == 7:
                return copy.deepcopy(purchase)
            return copy.deepcopy(state["rows"][(resource, identifier)])

        async def preflight(self, kind, values, source):
            if state["preflightFail"]:
                raise HubError(state["preflightFail"],409)
            return {"checkedAt":"2026-11-14T00:00:00Z"}

        async def inventory_snapshot(self, warehouse_id):
            return {"warehouse_id": warehouse_id, "warehouse_name": "仓库甲", "rows": [
                {"id": 11, "sku": "0012", "batch_no": "B1", "quantity": 20, "available": 20,
                 "defective": 0, "unavailable_other": 0, "revision": 1, "ledger_version": 3,
                 "updated_at": "2026-11-14T00:00:00"}]}

        async def write(self, method, path, body):
            state["writes"].append((method,path,copy.deepcopy(body)))
            if path.startswith('/api/v1/workflows/shipping-plans/'):
                target = int(path.split('/')[-2])
                state['rows'][('shipping-plans', target)]['approval_status'] = '待审核'
                return state['rows'][('shipping-plans', target)]
            if path.startswith('/api/v1/stock-counts/'):
                parts = path.split('/')
                target = int(parts[4])
                row = state['rows'][('stock-counts', target)]
                assert body['revision'] == row['revision']
                row['revision'] += 1
                if method == 'PUT':
                    row['counts'] = copy.deepcopy(body['counts'])
                else:
                    row['state'] = {'submit': 'submitted', 'post': 'posted'}[parts[-1]]
                return copy.deepcopy(row)
            if path.startswith('/api/v1/workflows/supplier-deliveries/'):
                target = int(path.split('/')[-2])
                row = state['rows'][('supplier-deliveries', target)]
                if path.endswith('/receive'):
                    row['status_text'] = '已收货'
                    state['rows'][('inbound-orders', 901)] = {'id': 901, 'order_sn': 'IB-DEL-8', 'status_text': '待入库',
                        'purchase_order_sn': row['purchase_order_sn'], 'item_list': copy.deepcopy(row['item_list'])}
                else:
                    row['item_list'] = copy.deepcopy(body['item_list'])
                return copy.deepcopy(row)
            if path.startswith('/api/v1/stock/outbound-orders/'):
                if state['batchFail']:
                    return {'success': 0, 'fail': 1, 'failList': [{'id': body['ids'][0]}]}
                return {'success': 1, 'fail': 0, 'failList': []}
            if method == 'PUT':
                resource, target = path.removeprefix('/api/v1/').split('/')
                state['rows'][(resource, int(target))].update(copy.deepcopy(body))
                return copy.deepcopy(state['rows'][(resource, int(target))])
            resource=path.removeprefix("/api/v1/")
            state["next"]+=1
            row={"id":state["next"],"tenant_id":1,"status_text":"待入库",**copy.deepcopy(body)}
            if resource == 'stock-counts':
                row.update({'snapshot': await self.inventory_snapshot(body['warehouse_id']), 'revision': 1, 'counts': [], 'state': 'draft'})
            state["rows"][(resource,row["id"])]=row
            if state["loseReply"]:
                raise HubError("ERP_RESULT_UNCERTAIN",409)
            return row

        async def detail(self, resource, identifier):
            return copy.deepcopy(state["rows"][(resource,identifier)])

        async def find(self, resource, field, value):
            return next((copy.deepcopy(row) for (r,i),row in state["rows"].items() if r==resource and row.get(field)==value),None)

        async def received_inbound(self, identifier):
            return copy.deepcopy(state['rows'][('inbound-orders', 901)])

        async def posting_evidence(self, identifier):
            row = state['rows'][('outbound-orders', identifier)]
            return [{'resource': 'outbound-orders', 'record_id': identifier, 'sku': r['sku'],
                     'delta_quantity': -int(r['quantity'])} for r in row['item_list']]

        async def transfer_state(self, identifier):
            return {'record_id': identifier, 'state': 'received'}

    @asynccontextmanager
    async def factory(*args):
        yield ERP()
    c.business_form_gateway_factory=factory
    return SimpleNamespace(x=x,c=c,approver=approver,state=state)


def create_receipt(env, key="receipt-1", text=None):
    return asyncio.run(env.c.business_forms.create(env.x.scope, ExtractFormBody(businessType="INBOUND_ORDER",storeId="SA",
        sourceResource="purchase-orders",sourceId=7,text=text or "签收单号：RECEIPT-1\n入库类型：0\nSKU,实收数量\n0012,12"), key))


def approve(env, form):
    return env.c.business_forms.approve(env.approver,form["id"],FormDecisionBody(revision=form["revision"]))


def test_form_pages_filter_authorized_rows_before_paging_without_200_row_cap(forms_env):
    from commerce_hub.foundation.clock import new_id, utcnow
    from commerce_hub.infrastructure.business_form_models import BusinessForm

    e = forms_env
    form = create_receipt(e)
    with e.x.db.uow() as session:
        template = session.get(BusinessForm, form["id"])
        for number in range(215):
            session.add(BusinessForm(
                id=new_id(), tenant_id=template.tenant_id, environment=template.environment,
                store_ids=["SA"] if number < 205 else ["SX"], business_type=template.business_type,
                creator_id=template.creator_id, creator_epoch=template.creator_epoch,
                state="NEEDS_COMPLETION" if number < 205 else "PENDING_APPROVAL", revision=1,
                values_json=template.values_json, source_json=template.source_json,
                provenance_json=template.provenance_json, request_key="page-" + str(number),
                request_hash=template.request_hash, updated_at=utcnow(),
            ))
    pages = [e.c.business_forms.list(e.x.scope, page, 100) for page in [1, 2, 3]]
    assert [len(page["items"]) for page in pages] == [100, 100, 6]
    assert all(page["pagination"]["totalRows"] == 206 for page in pages)
    assert len({row["id"] for page in pages for row in page["items"]}) == 206
    assert all(row["storeIds"] == ["SA"] for page in pages for row in page["items"])
    filtered = e.c.business_forms.list(e.x.scope, 1, 10, "PENDING_APPROVAL")
    assert filtered["pagination"]["totalRows"] == 1
    assert filtered["items"][0]["id"] == form["id"]


def test_platform_generation_approval_and_manual_submit_are_separate_durable_steps(forms_env):
    e=forms_env
    form=create_receipt(e)
    assert form["state"]=="PENDING_APPROVAL" and e.state["writes"]==[]
    with pytest.raises(HubError,match="FORM_APPROVAL_REQUIRED"):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope,form["id"],1))
    approved=approve(e,form)
    assert approved["state"]=="APPROVED" and e.state["writes"]==[]
    restarted=Container(e.c.settings,e.x.db,e.x.store)
    restarted.business_form_gateway_factory=e.c.business_form_gateway_factory
    assert restarted.business_forms.get(e.approver,form["id"])["state"]=="APPROVED"
    receipt=asyncio.run(restarted.business_form_executions.execute(e.x.scope,form["id"],1))
    assert receipt["erpNo"].startswith("BF-") and receipt["erpStatus"]=="待入库"
    assert len(e.state["writes"])==1
    payload=e.state["writes"][0][2]
    assert payload["quantity"]==12 and payload["type"]==0
    assert payload["freight"] is None and payload["other_fee"] is None
    assert asyncio.run(restarted.business_form_executions.execute(e.x.scope,form["id"],1))["idempotent"] is True
    assert len(e.state["writes"])==1


def test_missing_receipt_quantity_blocks_approval_instead_of_using_planned_quantity(forms_env):
    e=forms_env
    form=create_receipt(e,text="入库类型：0\nSKU,实收数量\n0012,")
    assert form["state"]=="NEEDS_COMPLETION"
    assert form["values"]["item_list"][0]["quantity"] is None
    with pytest.raises(HubError):
        approve(e,form)
    assert e.state["writes"]==[]


def test_edit_approved_form_invalidates_approval_and_preserves_audit(forms_env):
    e=forms_env
    f=create_receipt(e)
    approve(e,f)
    revised=asyncio.run(e.c.business_forms.edit(e.x.scope,f["id"],EditFormBody(revision=1,
        values={"item_list":[{"sku":"0012","quantity":10}]},reason="核对真实签收数量")))
    assert revised["revision"]==2 and revised["state"]=="PENDING_APPROVAL" and revised["approvedBy"] is None
    assert revised["provenance"]["item_list"]["source"]=="MANUAL"
    with pytest.raises(HubError,match="FORM_APPROVAL_REQUIRED"):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope,f["id"],2))
    approve(e,revised)
    assert e.state["writes"]==[]


def test_source_change_blocks_before_first_write_and_requires_review(forms_env):
    e=forms_env
    f=create_receipt(e)
    approve(e,f)
    e.state["preflightFail"]="FORM_SOURCE_CHANGED"
    with pytest.raises(HubError,match="FORM_SOURCE_CHANGED"):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope,f["id"],1))
    assert e.state["writes"]==[]
    assert e.c.business_forms.get(e.x.scope,f["id"])["state"]=="NEEDS_REVIEW"


def test_lost_create_reply_is_reconciled_readonly_and_never_repeated(forms_env):
    e=forms_env
    f=create_receipt(e)
    approve(e,f)
    e.state["loseReply"]=True
    with pytest.raises(HubError,match="FORM_RECONCILIATION_REQUIRED"):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope,f["id"],1))
    assert len(e.state["writes"])==1
    with pytest.raises(HubError,match="FORM_RECONCILIATION_REQUIRED"):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope,f["id"],1))
    r=asyncio.run(e.c.business_form_executions.reconcile(e.x.scope,f["id"]))
    assert r["idempotent"] is True and len(e.state["writes"])==1


def test_approver_revocation_and_creator_self_approval_are_blocked(forms_env):
    e=forms_env
    f=create_receipt(e)
    with e.x.db.uow() as s:
        s.get(Actor,e.x.scope.actor_id).roles=["ANALYST","EXECUTOR","APPROVER"]
    with pytest.raises(HubError,match="APPROVER_MUST_DIFFER"):
        e.c.business_forms.approve(e.x.scope,f["id"],FormDecisionBody(revision=1))
    approve(e,f)
    with e.x.db.uow() as s:
        s.get(Actor,e.approver.actor_id).enabled=False
    with pytest.raises(HubError,match="APPROVAL_ACCESS_REVOKED"):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope,f["id"],1))
    assert e.state["writes"]==[]


def test_creation_idempotency_and_cross_store_access(forms_env):
    e=forms_env
    first=create_receipt(e)
    assert create_receipt(e)["id"]==first["id"]
    with pytest.raises(HubError,match="IDEMPOTENCY_CONFLICT"):
        create_receipt(e,text="SKU,实收数量\n0012,20")
    other=e.c.auth.resolve_scope(e.c.auth.login("support-b","synthetic-test-password").token)
    with pytest.raises(HubError,match="FORM_SCOPE_DENIED"):
        e.c.business_forms.get(other,first["id"])


def test_http_workflow_requires_csrf_and_never_writes_on_approval(forms_env):
    e=forms_env
    f=create_receipt(e)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(e.c)),base_url="http://127.0.0.1:8000") as client:
            assert (await client.get('/workbench/business-forms')).status_code==303
            login=await client.post('/auth/login',headers={"Origin":"http://127.0.0.1:8000"},json={"username":"form-approver","password":"form-approver-password"})
            assert login.status_code==200
            path=f'/api/v1/business-forms/{f["id"]}/approve'
            assert (await client.post(path,json={"revision":1})).status_code==403
            headers={"Origin":"http://127.0.0.1:8000","X-CSRF-Token":login.json()["csrfToken"]}
            response=await client.post(path,json={"revision":1},headers=headers)
            assert response.status_code==200 and response.json()["state"]=="APPROVED"
            assert e.state["writes"]==[]
            assert (await client.get('/workbench/business-forms')).status_code==200
            original=await client.get(f'/api/v1/business-forms/{f["id"]}/documents/0')
            assert original.status_code==200 and '签收单号' in original.content.decode('utf8')
            assert original.headers['content-disposition'].startswith("attachment; filename*=UTF-8''")
    asyncio.run(run())


def test_separate_draft_cannot_resubmit_same_receipt_evidence(forms_env):
    e = forms_env
    first = create_receipt(e)
    second = create_receipt(e, key='separate-platform-draft')
    approve(e, first)
    approve(e, second)
    asyncio.run(e.c.business_form_executions.execute(e.x.scope, first['id'], 1))
    with pytest.raises(HubError, match='FORM_DUPLICATE_SUBMISSION'):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope, second['id'], 1))
    assert len(e.state['writes']) == 1


@pytest.mark.parametrize(('kind', 'values', 'resource', 'source_id', 'expected_calls'), [
    ('SHIPPING_PLAN', {'warehouse_name':'仓库甲', 'channel':'海运', 'destination':'美国', 'item_list':[{'sku':'0012','quantity':12}]}, None, None, 2),
    ('STOCK_COUNT', {'warehouse_id':2,'reason':'盘点核对','item_list':[{'inventory_id':11,'good':18,'defective':0}]}, None, None, 3),
    ('LOGISTICS_UPDATE', {'carrier':'物流甲','tracking_no':'TRACK12','box_count':2}, 'shipments', 8, 1),
    ('LOGISTICS_COST', {'bill_no':'BILL-8','counterparty':'物流甲','currency':'CNY','amount':'12.35','occurred_at':'2026-11-14','reason':'真实账单'}, 'shipments', 8, 1),
    ('WAREHOUSE_CREATE', {'warehouse_code':'W03','name':'仓库丙','warehouse_type':'本地仓','country':'中国','manager':'甲','reason':'新增仓库'}, None, None, 1),
    ('SUPPLIER_RECEIPT', {'receipt_no':'R8','reason':'核对签收','item_list':[{'sku':'0012','quantity':12}]}, 'supplier-deliveries', 8, 1),
    ('QUALITY_INSPECTION', {'reason':'实物质检','item_list':[{'sku':'0012','available_qty':12,'defective_qty':0}]}, 'supplier-deliveries', 8, 1),
    ('OUTBOUND_CONFIRM', {'reason':'实物扫码','item_list':[{'sku':'0012','quantity':12}]}, 'outbound-orders', 8, 1),
    ('TRANSFER_RECEIVE', {'reason':'到仓签收','item_list':[{'sku':'0012','quantity':12}]}, 'outbound-orders', 8, 1),
    ('OUTBOUND_ORDER', {'warehouse_name':'仓库甲','reason':'实际领用','item_list':[{'sku':'0012','quantity':12}]}, None, None, 1),
    ('TRANSFER_ORDER', {'warehouse_name':'仓库甲','to_warehouse_name':'仓库乙','reason':'实际调拨','item_list':[{'sku':'0012','quantity':12}]}, None, None, 1),
    ('STOCK_ADJUSTMENT', {'reason':'已审批差异'}, 'stock-counts', 8, 1),
    ('WAREHOUSE_UPDATE', {'warehouse_code':'W03','name':'仓库丙','warehouse_type':'本地仓','country':'中国','manager':'甲','reason':'修改仓库'}, 'warehouses', 8, 1),
])
def test_document_types_follow_approved_then_manual_submit(forms_env, kind, values, resource, source_id, expected_calls):
    import json
    e = forms_env
    if resource:
        e.state['rows'][(resource, source_id)] = {'id':source_id,'shipment_id':'SHIP8','delivery_no':'DEL-8',
            'purchase_order_sn':'PO-7','status_text':'未收货','revision':3,'item_list':[{'sku':'0012','quantity':12}]}
    form = asyncio.run(e.c.business_forms.create(e.x.scope, ExtractFormBody(businessType=kind,storeId='SA',
        sourceResource=resource,sourceId=source_id,text=json.dumps(values, ensure_ascii=False)), 'typed-document'))
    assert form['state'] == 'PENDING_APPROVAL'
    approve(e, form)
    assert e.state['writes'] == []
    receipt = asyncio.run(e.c.business_form_executions.execute(e.x.scope, form['id'], 1))
    assert receipt['state'] == 'SUCCEEDED' and len(e.state['writes']) == expected_calls
    if kind == 'SUPPLIER_RECEIPT':
        assert receipt['inboundNo'] == 'IB-DEL-8' and receipt['erpNo'] == 'IB-DEL-8'
    if kind == 'STOCK_COUNT':
        assert not any(path.endswith('/post') for _, path, _ in e.state['writes'])
    if kind == 'SHIPPING_PLAN':
        assert e.state['writes'][-1][1].endswith('/submit')


def test_batch_partial_failure_is_not_reported_as_success(forms_env):
    e = forms_env
    e.state['rows'][('outbound-orders', 8)] = {'id':8, 'item_list':[{'sku':'0012','quantity':12}]}
    form = asyncio.run(e.c.business_forms.create(e.x.scope, ExtractFormBody(businessType='OUTBOUND_CONFIRM',storeId='SA',
        sourceResource='outbound-orders',sourceId=8,text='原因：扫码出库\nSKU,数量\n0012,12'), 'outbound-1'))
    approve(e, form)
    e.state['batchFail'] = True
    with pytest.raises(HubError, match='FORM_RECONCILIATION_REQUIRED'):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope, form['id'], 1))
    assert e.c.business_forms.get(e.x.scope, form['id'])['execution']['error'] == 'ERP_BATCH_ITEM_FAILED'


def test_interrupted_submission_stays_readonly_and_does_not_resend(forms_env):
    from datetime import timedelta
    from commerce_hub.foundation.clock import iso, utcnow
    from commerce_hub.infrastructure.business_form_models import BusinessForm, BusinessFormExecution
    e = forms_env
    form = create_receipt(e)
    approve(e, form)
    with e.x.db.uow() as session:
        session.get(BusinessForm, form['id']).state = 'EXECUTING'
        session.add(BusinessFormExecution(form_id=form['id'],execution_key=form['id']+'-v1',revision=1,state='RUNNING',
            receipt={'phase':'CREATE_SENT','reconcileAfter':iso(utcnow()+timedelta(seconds=180))}))
    with pytest.raises(HubError,match='FORM_EXECUTION_IN_PROGRESS'):
        asyncio.run(e.c.business_form_executions.reconcile(e.x.scope,form['id']))
    with e.x.db.uow() as session:
        record = session.get(BusinessFormExecution,form['id'])
        record.receipt = {**record.receipt,'reconcileAfter':iso(utcnow()-timedelta(seconds=1))}
    with pytest.raises(HubError,match='FORM_RECONCILIATION_REQUIRED'):
        asyncio.run(e.c.business_form_executions.reconcile(e.x.scope,form['id']))
    assert e.state['writes'] == []


def test_original_form_evidence_is_immutable_downloadable_and_scope_checked(forms_env):
    e = forms_env
    text = '签收单号：R-ORIGINAL\n入库类型：0\nSKU,实收数量\n0012,12'
    form = create_receipt(e, text=text)
    assert len(form['documents']) == 1 and 'documents' not in form['source']
    raw, name = e.c.business_forms.document(e.approver,form['id'],0)
    assert raw.decode('utf8') == text and name.endswith('.txt')
    revised = asyncio.run(e.c.business_forms.edit(e.x.scope,form['id'],EditFormBody(revision=1,
        values={'item_list':[{'sku':'0012','quantity':10}]},reason='核对签收数量')))
    assert revised['documents'] == form['documents']
    assert e.c.business_forms.document(e.approver,form['id'],0)[0] == raw
    other=e.c.auth.resolve_scope(e.c.auth.login('support-b','synthetic-test-password').token)
    with pytest.raises(HubError,match='FORM_SCOPE_DENIED'):
        e.c.business_forms.document(other,form['id'],0)


def test_workspace_admin_can_approve_and_submit_own_form(forms_env):
    e = forms_env
    with e.x.db.uow() as session:
        session.get(Actor, e.x.scope.actor_id).roles = ["ADMIN"]
    form = create_receipt(e)
    approved = e.c.business_forms.approve(e.x.scope, form["id"], FormDecisionBody(revision=1))
    assert approved["approvedBy"] == approved["createdBy"] == e.x.scope.actor_id
    assert e.state["writes"] == []
    with e.x.db.uow() as session:
        session.get(Actor, e.x.scope.actor_id).roles = ["ANALYST", "APPROVER", "EXECUTOR"]
    with pytest.raises(HubError, match="FORM_APPROVAL_EXPIRED"):
        asyncio.run(e.c.business_form_executions.execute(e.x.scope, form["id"], 1))
    assert e.state["writes"] == []
    with e.x.db.uow() as session:
        session.get(Actor, e.x.scope.actor_id).roles = ["ADMIN"]
    result = asyncio.run(e.c.business_form_executions.execute(e.x.scope, form["id"], 1))
    assert result["state"] == "SUCCEEDED" and len(e.state["writes"]) == 1


def test_workspace_admin_can_edit_another_employees_form_and_reject_own(forms_env):
    e = forms_env
    form = create_receipt(e)
    with e.x.db.uow() as session:
        session.get(Actor, e.approver.actor_id).roles = ["ADMIN"]
    edited = asyncio.run(e.c.business_forms.edit(e.approver, form["id"], EditFormBody(revision=1,
        values={"item_list": [{"sku": "0012", "quantity": 10}]}, reason="管理员核对签收数量")))
    assert edited["revision"] == 2
    assert edited["provenance"]["item_list"]["actorId"] == e.approver.actor_id
    with e.x.db.uow() as session:
        session.get(Actor, e.x.scope.actor_id).roles = ["ADMIN"]
    rejected = e.c.business_forms.reject(e.x.scope, form["id"], FormDecisionBody(revision=2))
    assert rejected["state"] == "REJECTED" and e.state["writes"] == []


def test_pdf_upload_http_extracts_and_preserves_original_without_erp_writes(forms_env):
    import base64
    from pathlib import Path
    e = forms_env
    raw = (Path(__file__).resolve().parents[2] / "tests/fixtures/business_forms/receipt.pdf").read_bytes()

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(e.c)), base_url="http://127.0.0.1:8000") as client:
            headers = {"Origin": "http://127.0.0.1:8000"}
            login = await client.post("/auth/login", headers=headers,
                                      json={"username": "support-a", "password": "synthetic-test-password"})
            headers.update({"X-CSRF-Token": login.json()["csrfToken"], "Idempotency-Key": "pdf-upload"})
            response = await client.post("/api/v1/business-forms/extract", headers=headers, json={
                "businessType": "INBOUND_ORDER", "storeId": "SA", "sourceResource": "purchase-orders", "sourceId": 7,
                "filename": "receipt.pdf", "contentBase64": base64.b64encode(raw).decode(),
            })
            assert response.status_code == 200, response.text
            form = response.json()
            assert form["state"] == "PENDING_APPROVAL" and form["issues"] == []
            assert form["values"]["type"] == 0 and form["values"]["freight"] == "0"
            assert [row["quantity"] for row in form["values"]["item_list"]] == [12, 12, 12]
            assert form["source"]["extraction"]["method"] == "PDF_TEXT"
            assert form["provenance"]["warehouse_name"]["source"] == "FORM_TEXT"
            assert (await client.get(form["documents"][0]["url"])).content == raw
            repeated = await client.post("/api/v1/business-forms/extract", headers=headers, json={
                "businessType": "INBOUND_ORDER", "storeId": "SA", "sourceResource": "purchase-orders", "sourceId": 7,
                "filename": "receipt.pdf", "contentBase64": base64.b64encode(raw).decode(),
            })
            assert repeated.json()["id"] == form["id"]
            assert e.state["writes"] == []
    asyncio.run(run())


def test_reextract_saved_pdf_fills_unknowns_preserves_manual_values_and_clears_approval(forms_env):
    import base64
    from pathlib import Path
    from commerce_hub.infrastructure.business_form_models import BusinessForm
    e = forms_env
    raw = (Path(__file__).resolve().parents[2] / "tests/fixtures/business_forms/receipt.pdf").read_bytes()
    body = ExtractFormBody(businessType="INBOUND_ORDER", storeId="SA", sourceResource="purchase-orders", sourceId=7,
                           filename="receipt.pdf", contentBase64=base64.b64encode(raw).decode())
    form = asyncio.run(e.c.business_forms.create(e.x.scope, body, "reextract-pdf"))
    approve(e, form)
    with e.x.db.uow() as session:
        row = session.get(BusinessForm, form["id"])
        row.values_json = {"warehouse_name": "人工核定仓库", "freight": "7", "item_list": [{"sku": "0012", "quantity": None}]}
        row.provenance_json = {"warehouse_name": {"source": "MANUAL"}, "freight": {"source": "MANUAL"},
                               "item_list": {"source": "ERP_SKU_ONLY"}}
    revised = asyncio.run(e.c.business_forms.reextract(e.x.scope, form["id"], FormDecisionBody(revision=1)))
    assert revised["revision"] == 2 and revised["state"] == "PENDING_APPROVAL"
    assert revised["approvedBy"] is None
    assert revised["values"]["warehouse_name"] == "人工核定仓库" and revised["values"]["freight"] == "7"
    assert revised["values"]["receipt_no"] == "TEST-RCV-20261118-001"
    assert len(revised["values"]["item_list"]) == 3
    assert revised["source"]["extraction"]["method"] == "PDF_TEXT"
    assert revised["documents"] == form["documents"]
    assert any(event["action"] == "FORM_REEXTRACTED" for event in revised["events"])
    assert e.state["writes"] == []
    with pytest.raises(HubError, match="FORM_REVISION_CONFLICT"):
        asyncio.run(e.c.business_forms.reextract(e.x.scope, form["id"], FormDecisionBody(revision=1)))


def test_reextract_is_blocked_for_other_actor_or_executed_forms(forms_env):
    e = forms_env
    form = create_receipt(e)
    with e.x.db.uow() as session:
        session.get(Actor, e.approver.actor_id).roles = ["APPROVER", "ANALYST"]
    with pytest.raises(HubError, match="FORM_CREATOR_REQUIRED"):
        asyncio.run(e.c.business_forms.reextract(e.approver, form["id"], FormDecisionBody(revision=1)))
    approve(e, form)
    asyncio.run(e.c.business_form_executions.execute(e.x.scope, form["id"], 1))
    with pytest.raises(HubError, match="FORM_EXECUTION_IMMUTABLE"):
        asyncio.run(e.c.business_forms.reextract(e.x.scope, form["id"], FormDecisionBody(revision=1)))
