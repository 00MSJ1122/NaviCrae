import copy
import base64
import csv
import hashlib
import io
import json
import re
import secrets
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, insert, select
from sqlalchemy.exc import IntegrityError
from .catalog import ROOT, SPEC, CATALOG, RESOURCES, validation_schema
from .database import Database, dumps, environment, unpack
from .queries import Queries, total_known
from .security import ErpError, Security, now, require
from .service import whole, number

METHODS = {'get', 'post', 'put', 'delete', 'patch'}


def envelope(data):
    return {'code': 0, 'message': 'success', 'data': data}


def create_app(db=None, bootstrap=True):
    db = db or Database()
    security, service = Security(db), Queries(db)
    if bootstrap:
        security.bootstrap()
    app = FastAPI(title='自有 ERP', docs_url='/docs', openapi_url='/local-openapi.json')
    app.state.db, app.state.service, app.state.security = db, service, security

    @app.exception_handler(ErpError)
    async def erp_error(_, exc):
        return JSONResponse({'code': exc.code, 'message': exc.message, 'details': exc.details}, status_code=exc.status)

    @app.exception_handler(IntegrityError)
    async def integrity_error(_, exc):
        return JSONResponse({'code': 'UNIQUE_CONFLICT', 'message': '记录唯一键或关联约束冲突'}, status_code=409)

    @app.get('/openapi.yaml')
    async def contract():
        result = copy.deepcopy(SPEC)
        result['servers'] = [{'url': 'http://127.0.0.1:8020/lingxing-erp'}]
        result['info']['title'] = '自有 ERP · 兼容教学接口'
        result['info']['description'] = '独立业务库；缺失数值保持未知。原接口兼容，扩展接口位于/api/local/。'
        return result

    @app.get('/static/ui-contract.json')
    async def ui_contract():
        return await contract()

    @app.get('/')
    async def home():
        return FileResponse(ROOT / 'web/index.html')

    @app.get('/manage')
    async def manage_page():
        return FileResponse(ROOT / 'web/manage.html')

    async def parse_body(request):
        if request.method in {'GET', 'DELETE'}:
            return {}
        raw = await request.body()
        require(len(raw) <= 10*1024*1024, '请求体超过10MB', status=413)
        if not raw:
            return {}
        if 'application/x-www-form-urlencoded' in request.headers.get('content-type', ''):
            return {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        try:
            value = json.loads(raw)
        except ValueError:
            raise ErpError('INVALID_JSON', '请求必须为合法JSON') from None
        require(isinstance(value, dict), 'JSON顶层必须为对象', status=400)
        return value

    def auth(c, request):
        header = request.headers.get('authorization', '')
        require(header.startswith('Bearer '), '需要登录', 'UNAUTHORIZED', 401)
        return security.authenticate(c, header[7:])

    async def endpoint(request, original_path=None):
        path = original_path or request.url.path.removeprefix(request.scope.get('root_path', ''))
        body, query = await parse_body(request), dict(request.query_params)
        method = request.method
        if path in {'/health', '/healthz', '/api/health'}:
            return {'status': 'ok', 'system': 'OWN_ERP', 'connectionId': environment().get('ERP_CONNECTION_ID'), 'businessDataSource': 'USER_MAINTAINED'}
        with db.transaction() as c:
            if method != 'GET':
                db.lock(c)
            if path == '/api/auth-server/oauth/access-token':
                return security.login(c, body.get('appId', ''), body.get('appSecret', ''))
            if path == '/api/auth-server/oauth/refresh':
                actor = security.authenticate(c, body.get('refreshToken', ''), refresh=True)
                require(body.get('appId') == actor['username'], '刷新账号不一致', 'UNAUTHORIZED', 401)
                return security.issue(c, actor)
            actor = auth(c, request)
            if path == '/api/session':
                raise ErpError('PASSWORD_REQUIRED', '必须使用独立ERP账号和密码登录', 401)
            if path == '/api/v1/me':
                return envelope({**actor, 'connectionId': environment().get('ERP_CONNECTION_ID')})
            if path.startswith('/api/local/'):
                return local(c, actor, path.removeprefix('/api/local/'), method, body, query)
            if path == '/api/v1/data-contract':
                security.permit(actor, 'products', 'GET')
                return {'kind': 'USER_MAINTAINED', 'connection_id': environment().get('ERP_CONNECTION_ID'),
                    'version': '1', 'resources': list(RESOURCES), 'missingPolicy': 'UNKNOWN_REQUIRES_MANUAL_COMPLETION',
                    'business_data_copied': False}
            if path.startswith('/api/v1/access/'):
                group = path.split('/')[4]
                if group == 'catalog':
                    require(actor['id'] == 1, '仅管理员查看权限目录', 'FORBIDDEN', 403)
                    return {'permissions': ['*']+[r+':'+p for r in RESOURCES for p in ['read', 'write', 'delete']],
                            'scope': {'shops': 'store-authorizations.id', 'warehouses': 'warehouses.id'},
                            'scope_supported_resources': list(RESOURCES)}
                rid = int(path.split('/')[5]) if len(path.split('/')) > 5 else None
                return security.manage(c, actor, group, None if method == 'GET' else body, rid)
            if not path.startswith('/api/v1/'):
                return legacy(c, actor, path, body)
            remainder = path.removeprefix('/api/v1/')
            parts = remainder.split('/')
            resource = parts[0]
            permission_resource = parts[1] if resource in {'workflows', 'record-context', 'stock'} and len(parts) > 1 else 'sales-orders' if resource == 'sales-workflow' else resource
            security.permit(actor, permission_resource, method, parts[-1] if len(parts) > 2 else None)
            if remainder == 'dashboard':
                return service.dashboard(c, actor)
            if remainder == 'agent-coverage':
                require(actor.get('scope') is None, '完整性声明需要完整授权', 'SCOPE_DENIED', 403)
                return page([{'id': r['id'], **json.loads(r['data'])} for r in c.execute(select(db.coverage)).mappings()], query)
            if remainder == 'open-supply':
                supply = service.open_supply(c, actor, query)
                return {**supply, **page(supply['items'], query)}
            if remainder == 'manual-testing':
                return {'items': [], 'checks': [], 'status': 'NO_TEST_BUSINESS_DATA', 'message': '业务库为空；验收使用独立测试库'}
            if remainder == 'inventory-aging':
                return service.aging(c, actor, query)
            if remainder == 'stock/balances':
                return service.balances(c, actor, query)
            if remainder == 'stock/ledger':
                rows = [unpack(r) for r in c.execute(select(db.tables['stock_ledger'])).mappings()]
                require(actor.get('scope') is None, '库存流水跨范围查询被拒绝', 'SCOPE_DENIED', 403)
                for k in ('resource', 'record_id', 'inventory_id'):
                    if query.get(k):
                        rows = [r for r in rows if str(r.get(k)) == query[k]]
                return page(rows, query)
            if remainder == 'stock/transfers':
                rows = []
                for r in c.execute(select(db.tables['stock_transfers'])).mappings():
                    source = service.get(c, 'outbound-orders', r['record_id'])
                    if service.visible(c, 'outbound-orders', source, actor):
                        rows.append({**dict(r), **{k: source.get(k) for k in ['order_sn', 'warehouse_name', 'to_warehouse_name', 'item_list', 'quantity', 'store_id', 'store_name']}})
                return page(rows, query)
            if resource == 'stock' and len(parts) == 3:
                return service.batch_stock(c, actor, parts[1], parts[2], body)
            if resource == 'record-context' and len(parts) == 3:
                row = service.get(c, parts[1], int(parts[2]), actor)
                return {'record': row, 'resource': parts[1], 'items': row.get('item_list') or [],
                    'related': service.related(c, parts[1], row), 'timeline': []}
            if resource == 'workflows' and len(parts) == 4:
                result = service.idempotent(c, actor, path, body,
                    lambda: service.workflow(c, actor, parts[1], int(parts[2]), parts[3], body))
                return envelope(result)
            if resource == 'sales-workflow':
                result = service.idempotent(c, actor, path, body,
                    lambda: service.sales(c, actor, int(parts[1]), parts[2] if len(parts) > 2 else None, body))
                return envelope(result)
            if resource == 'stock-counts':
                if len(parts) == 1 and method == 'GET':
                    result = service.list(c, resource, query, actor)
                    result['items'] = [service.count_view(r) for r in result['items']]
                    return result
                if len(parts) == 1 and method == 'POST':
                    return service.count_view(service.count_create(c, actor, body))
                if len(parts) == 2:
                    return service.count_view(service.get(c, resource, int(parts[1]), actor)) if method == 'GET' else service.count_update(c, actor, int(parts[1]), body)
                if len(parts) == 3:
                    return service.idempotent(c, actor, path, body, lambda: service.count_action(c, actor, int(parts[1]), parts[2], body))
            if resource == 'sales-returns':
                if len(parts) == 1 and method == 'GET':
                    result = service.list(c, resource, query, actor)
                    result['items'] = [service.return_view(c, r) for r in result['items']]
                    return result
                if len(parts) == 1 and method == 'POST':
                    return envelope(service.return_view(c, service.return_create(c, actor, body)))
                if len(parts) == 2:
                    return envelope(service.return_view(c, service.get(c, resource, int(parts[1]), actor)))
                if len(parts) == 3:
                    return envelope(service.idempotent(c, actor, path, body, lambda: service.returns(c, actor, int(parts[1]), parts[2], body)))
            if resource == 'purchase-amendments':
                if len(parts) == 1 and method == 'POST':
                    po = service.get(c, 'purchase-orders', body['purchase_id'], actor)
                    proposed = body.get('proposed')
                    require(proposed and body.get('reference') and body.get('reason'), '变更编号、原因和内容必填')
                    require(not any(r.get('reference') == body['reference'] for r in service.all(c, resource)), '变更编号重复')
                    return service.create(c, resource, {**body, 'original': {k: po.get(k) for k in proposed}, 'state': 'draft'}, actor, internal=True)
                if len(parts) == 3:
                    return service.idempotent(c, actor, path, body, lambda: service.amendment(c, actor, int(parts[1]), parts[2], body))
            if resource == 'listing-dimensions':
                listing = service.get(c, 'listings', int(parts[1]), actor)
                if method == 'GET':
                    return listing.get('dimensions') or {'listing_id': listing['id'], 'binding_candidates': [], 'version': 0}
                service.change(c, 'listings', listing['id'], {'dimensions': body}, actor, internal=True)
                return body
            if resource in {'supplier-quotes', 'exchange-rates', 'service-templates', 'sales-targets', 'sales-policies'}:
                if len(parts) == 1 and method == 'POST':
                    return envelope(service.idempotent(c, actor, path, body, lambda: service.append_version(c, actor, resource, body)))
                if len(parts) == 1:
                    result = service.list(c, resource, {**query, 'offset': 0, 'limit': 5000}, actor)
                    if query.get('history') not in {'1', 'true'}:
                        identities = {'supplier-quotes': ['quote_no'], 'exchange-rates': ['base_currency', 'quote_currency', 'effective_date'],
                            'service-templates': ['template_no'], 'sales-targets': ['target_no'], 'sales-policies': ['kind', 'policy_no']}[resource]
                        allrows = service.all(c, resource)
                        result['items'] = [r for r in result['items'] if not any(all(o.get(k) == r.get(k) for k in identities) and o['version'] > r['version'] for o in allrows)]
                    return page(result['items'], query)
                if remainder == 'service-templates/preview':
                    template = service.get(c, resource, body['template_id'], actor)
                    order = service.get(c, 'sales-orders', body['order_id'], actor)
                    context = {**order, 'sku': body.get('sku')}
                    def render(value):
                        for key in re.findall(r'\{\{\s*(\w+)\s*\}\}', value):
                            require(context.get(key) is not None, '模板变量'+key+'未知')
                        return re.sub(r'\{\{\s*(\w+)\s*\}\}', lambda m: str(context[m[1]]), value)
                    return {'subject': render(template['subject_template']), 'body': render(template['body_template']), 'sent': False}
                if remainder == 'exchange-rates/history':
                    return service.list(c, resource, {k: v for k, v in query.items() if k != 'date'}, actor)
                if remainder == 'sales-policies/trial':
                    return envelope(service.policy_trial(c, actor, body))
            if resource == 'commercial-invoices' and method != 'GET':
                return service.idempotent(c, actor, path, body, lambda: service.invoices(c, actor,
                    int(parts[1]) if len(parts) > 1 else None, parts[2] if len(parts) > 2 else 'edit', body))
            if resource == 'customer-voice':
                if method == 'GET':
                    return service.voices(c, actor, query)
                t = db.tables['customer_voice_events']
                require(body.get('note') and body.get('request_key'), '处理说明和请求编号必填')
                c.execute(insert(t).values(**{k: v for k, v in body.items() if k in t.c}, created_at=now()))
                return {'record_id': body.get('record_id'), 'handling_status': body.get('handling_status')}
            if resource in {'accounts-receivable', 'accounts-payable'}:
                require(actor.get('scope') is None, '往来账跨范围查询被拒绝', 'SCOPE_DENIED', 403)
                source = 'purchase-orders' if resource == 'accounts-payable' else 'sales-orders'
                rows = []
                for r in service.filter(service.all(c, source), query):
                    payments = [p for p in r.get('payments') or [] if not p.get('reversed')]
                    paid = sum((Decimal(p['amount']) for p in payments), Decimal(0)) if payments else None
                    due = r.get('amount')
                    rows.append({'id': r['id'], 'order_sn': r['order_sn'], 'counterparty': r.get('supplier_name', r.get('buyer')),
                        'currency': r.get('purchase_currency', r.get('currency')), 'due_amount': due, 'recorded_paid': paid,
                        'balance': Decimal(str(due))-paid if due is not None and paid is not None else None,
                        'reversed_amount': None, 'order_status': r.get('status_text'), 'voucher_ids': [p['finance_id'] for p in payments],
                        'evidence_status': 'verified' if paid is not None else 'legacy_unverified'})
                return page(rows, query)
            if resource == 'logistics-directory':
                kind = query.get('kind', 'carrier')
                require(kind in {'carrier', 'channel'}, '目录类型不正确')
                if kind == 'channel':
                    rules = service.all(c, 'freight-rules')
                    return page([{'name': name, 'kind': 'channel'} for name in sorted({r['channel'] for r in rules if r.get('channel')})], query)
                rows = []
                for name in sorted({r.get('carrier') for r in service.all(c, 'shipments') if r.get('carrier')}):
                    shipments = service.exact(c, 'shipments', 'carrier', name)
                    rows.append({'name': name, 'shipment_count': len(shipments), 'shipments': shipments, 'kind': 'carrier'})
                return page(rows, query)
            if resource == 'logistics-costs':
                return page([r for r in service.all(c, 'finance') if r.get('type') == '头程运费'], query)
            if resource == 'freight-quote':
                rule = service.get(c, 'freight-rules', int(query.get('rule_id', 0)), actor)
                amount = number(query.get('quantity' if rule['billing_unit'] == 'PIECE' else 'weight_kg' if rule['billing_unit'] == 'KG' else 'volume_cbm'), '实际计费数量')
                rate, minimum = number(rule.get('unit_price'), '单价'), number(rule.get('minimum_fee'), '最低费用')
                return {'rule_id': rule['id'], 'currency': rule['currency'], 'billing_unit': rule['billing_unit'],
                    'billable_quantity': str(amount), 'unit_price': str(rate), 'minimum_fee': str(minimum),
                    'freight_amount': str(max(amount*rate, minimum)), 'proof': rule['proof'], 'estimated': True}
            if resource in {'sales-report', 'ad-report'}:
                rows = service.list(c, 'sales-orders' if resource == 'sales-report' else 'ad-campaigns', {**query, 'limit': 5000}, actor)['items']
                return {'source_count': len(rows), 'metrics': [['数据行数', len(rows), '当前查询范围'], ['金额', '未知', '缺少完整收款与费用证据']],
                    'summary': {'headers': ['编号', '币种', '金额'], 'rows': [[r.get('order_sn', r.get('campaign_name')), r.get('currency'), r.get('amount')] for r in rows]}}
            if resource == 'ad-traffic':
                require(actor.get('scope') is None, '广告跨范围查询被拒绝', 'SCOPE_DENIED', 403)
                return page([unpack(r) for r in c.execute(select(db.tables['ad_traffic_facts'])).mappings()], query)
            if resource == 'warehouse-export':
                require(actor['id'] == 1, '仅管理员导出', 'FORBIDDEN', 403)
                if method == 'POST':
                    sid = secrets.token_hex(16)
                    snapshot = {r: service.all(c, r) for r in RESOURCES if r not in {'users', 'audit-logs'}}
                    c.execute(insert(db.exports).values(id=sid, data=dumps(snapshot), created_at=now()))
                    return {'snapshot_id': sid, 'tables': list(snapshot)}
                export = c.execute(select(db.exports).where(db.exports.c.id == parts[1])).mappings().first()
                require(export, '快照不存在', 'NOT_FOUND', 404)
                if method == 'DELETE':
                    c.execute(delete(db.exports).where(db.exports.c.id == parts[1]))
                    return {'deleted': True}
                rows = json.loads(export['data']).get(parts[2], [])
                after = int(query.get('after', 0))
                batch = rows[after:after+500]
                return {'items': [{'record': r} for r in batch], 'next_cursor': after+len(batch), 'has_more': after+len(batch) < len(rows)}
            if resource in RESOURCES:
                if len(parts) == 1:
                    if method == 'GET':
                        return service.list(c, resource, query, actor)
                    if method == 'POST':
                        result = service.create(c, resource, body, actor)
                        return JSONResponse(json.loads(dumps(result)), status_code=201)
                if len(parts) == 2:
                    rid = int(parts[1])
                    if method == 'GET':
                        return service.get(c, resource, rid, actor)
                    if method == 'PUT':
                        return service.change(c, resource, rid, body, actor)
                    if method == 'DELETE':
                        return service.remove(c, resource, rid, actor)
            raise ErpError('NOT_IMPLEMENTED', '此接口尚未实现，不能作为业务成功使用', 501)

    def page(rows, query):
        offset, limit = int(query.get('offset', 0)), int(query.get('limit', 100))
        require(offset >= 0 and 1 <= limit <= 5000, '分页参数非法', status=400)
        return {'items': rows[offset:offset+limit], 'total': len(rows), 'limit': limit, 'offset': offset}

    def legacy(c, actor, path, body):
        mappings = {
            'getInboundShipmentList': 'fba-delivery-orders', 'shipmentPlanLists': 'shipping-plans',
            'getSummaryList': 'replenishment', 'purchaseOrderList': 'purchase-orders', 'getPurchasePlans': 'replenishment',
            'orders': 'sales-orders', 'inventoryDetails': 'inventory', 'productList': 'products',
            'batchGetProductInfo': 'products', 'getBatchDetailList': 'inventory', 'getBatchStatementList': 'inventory',
            'pageList': 'sales-orders', 'getInboundShipmentListMwsDetailList': 'shipments', 'shipmentDetailList': 'shipments',
            'wmsOrderList': 'outbound-orders', 'getStorageAllocationList': 'outbound-orders', 'getOrders': 'inbound-orders',
            'listInbound': 'inbound-orders', 'fbaWarehouseDetail': 'inventory', 'page': 'inventory', 'detail': 'shipping-plans'}
        resource = mappings.get(path.split('/')[-1])
        require(resource, '兼容查询不存在', 'NOT_FOUND', 404)
        if '/outbound/' in path:
            resource = 'outbound-orders'
        security.permit(actor, resource, 'GET')
        q = {k: str(v) for k, v in body.items() if k in {'sku', 'store_id', 'warehouse_id', 'offset', 'limit', 'q', 'field', 'match', 'date_from', 'date_to'}}
        result = service.list(c, resource, q, actor)
        return {'code': 0, 'message': 'success', 'error_details': [], 'request_id': secrets.token_hex(8),
            'response_time': now(), 'total': result['total'], 'data': result['items']}

    def local(c, actor, path, method, body, query):
        require(actor['id'] == 1 or method == 'GET' and actor.get('scope') is None, '仅管理员维护自有数据', 'FORBIDDEN', 403)
        if path == 'catalog':
            return {'resources': RESOURCES, 'tables': CATALOG, 'connectionId': environment().get('ERP_CONNECTION_ID'),
                'agentUrl': 'http://127.0.0.1:8015', 'missingPolicy': 'UNKNOWN', 'businessDataCopied': False}
        if path == 'coverage':
            if method == 'GET':
                return {'items': [json.loads(r['data']) for r in c.execute(select(db.coverage)).mappings()]}
            require(body.get('resource') and body.get('proof') and body.get('complete') is True, '完整性确认需要范围、人工声明及依据')
            require(body['resource'] in {'open-supply', 'sales', 'arrivals', 'losses', 'history', 'inbounds', 'quality'}, '完整性类型非法')
            service.get(c, 'store-authorizations', body['store_id'], actor)
            service.get(c, 'warehouses', body['warehouse_id'], actor)
            require(len(service.exact(c, 'products', 'sku', body.get('sku'))) == 1, '完整性SKU不存在')
            if body['resource'] == 'sales':
                from datetime import date
                require(body.get('period_start') and body.get('period_end'), '销售完整性声明须明确起止日期')
                require(date.fromisoformat(body['period_start']) <= date.fromisoformat(body['period_end']), '销售期间顺序错误')
            data = {**body, 'actor': actor['username'], 'confirmed_at': now()}
            rid = c.execute(insert(db.coverage).values(data=dumps(data))).inserted_primary_key[0]
            return {'id': rid, **data}
        if path == 'open-supply':
            return service.open_supply(c, actor, query)
        if path == 'quality':
            issues = []
            required = {'products': ['sku', 'name', 'supplier_name', 'cost', 'moq', 'procurement_lead_days', 'default_carton_qty'],
                'warehouses': ['warehouse_code', 'name', 'time_zone'], 'store-authorizations': ['store_name', 'platform', 'site'],
                'inventory': ['sku', 'wid', 'store_id', 'quantity', 'available', 'defective'],
                'replenishment': ['sku', 'store_name', 'daily_sales', 'safety_days', 'lead_days'],
                'purchase-orders': ['purchase_currency', 'purchase_user', 'planned_arrival', 'tax_rate', 'freight', 'other_fee']}
            for resource, fields in required.items():
                rows = service.all(c, resource)
                if not rows:
                    issues.append({'resource': resource, 'id': None, 'fields': fields, 'reason': '尚未录入该类业务数据'})
                for r in rows:
                    missing = [k for k in fields if r.get(k) is None or r[k] == '']
                    if missing:
                        issues.append({'resource': resource, 'id': r['id'], 'fields': missing, 'reason': '未知，请人工补齐'})
            return {'items': issues, 'total': len(issues), 'capturedAt': now()}
        if path == 'structure':
            return {'tables': len(CATALOG), 'paths': len(SPEC['paths']),
                'operations': sum(len(set(v) & METHODS) for v in SPEC['paths'].values()),
                'business_counts': {r: len(service.all(c, r)) for r in RESOURCES}, 'businessDataCopied': False}
        if path == 'parse-import':
            from openpyxl import load_workbook
            require(body.get('filename', '').lower().endswith('.xlsx'), '仅支持无宏的xlsx工作簿')
            try:
                content = base64.b64decode(body['content'], validate=True)
                require(len(content) <= 5*1024*1024, 'Excel文件不能超过5MB')
                workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
                sheet = workbook.active
                require(sheet.max_row <= 1001 and sheet.max_column <= 150, '单次最多导入1000行、150列')
                cells = list(sheet.iter_rows())
                require(cells, '工作簿没有字段标题')
                headers = [str(cell.value or '').strip() for cell in cells[0]]
                require(all(headers) and len(set(headers)) == len(headers), '字段标题不能为空或重复')
                rows = []
                for row in cells[1:]:
                    require(not any(cell.data_type == 'f' for cell in row), '请将公式转换为核实后的明确数值，不能用公式补造未知值')
                    values = {key: cell.value.isoformat() if hasattr(cell.value, 'isoformat') else cell.value
                              for key, cell in zip(headers, row) if cell.value is not None}
                    if values:
                        rows.append(values)
                workbook.close()
                return {'rows': rows, 'committed': False}
            except (KeyError, ValueError):
                raise ErpError('INVALID_EXCEL', 'Excel格式或内容不正确') from None
        if path.startswith('records/'):
            resource = path.split('/')[1]
            rid = int(path.split('/')[2]) if len(path.split('/')) == 3 else None
            if method == 'GET':
                return service.get(c, resource, rid, actor) if rid else service.list(c, resource, query, actor)
            if method == 'POST':
                return service.create(c, resource, body, actor, local=True)
            if method == 'PUT':
                return service.change(c, resource, rid, body, actor, local=True)
        if path.startswith('import/'):
            resource = path.split('/')[1]
            rows = body.get('rows')
            require(isinstance(rows, list) and 0 < len(rows) <= 1000, '导入需要1至1000行JSON记录')
            errors, created = [], []
            # Validation and uniqueness run inside a savepoint; preview never commits business rows.
            savepoint = c.begin_nested()
            for i, r in enumerate(rows, 1):
                try:
                    with c.begin_nested():
                        created.append(service.create(c, resource, r, actor, local=True)['id'])
                except ErpError as e:
                    errors.append({'row': i, 'code': e.code, 'message': e.message})
            if errors or body.get('preview', True):
                savepoint.rollback()
            else:
                savepoint.commit()
            return {'valid': not errors, 'errors': errors, 'rows': len(rows), 'committed': not errors and body.get('preview') is False,
                    'created': created if not errors and body.get('preview') is False else []}
        if path == 'agent-mapping':
            return agent_mapping(c, actor, body if method == 'POST' else None)
        raise ErpError('NOT_FOUND', '扩展接口不存在', 404)

    def agent_mapping(c, actor, body):
        profile_path = ROOT.parent / 'commerce-ai-hub/var/erp-profiles/operations-stores.json'
        if body is None:
            return json.loads(profile_path.read_text('utf8')) if profile_path.exists() else {'stores': []}
        stores = body.get('stores')
        require(isinstance(stores, list) and len(stores) <= 2, '最多明确映射原有两个业务店铺')
        require(len({s.get('localStoreId') for s in stores}) == len(stores), '本地店铺映射重复')
        mapped = []
        for m in stores:
            require(m.get('localStoreId') in {'ERP_S1', 'ERP_S2'}, '只允许映射现有ERP_S1或ERP_S2')
            store = service.get(c, 'store-authorizations', m['erpStoreId'], actor)
            require(all(store.get(k) for k in ['platform', 'store_name', 'site']), '店铺平台、名称及站点须完整')
            mapped.append({'localStoreId': m['localStoreId'], 'erpStoreId': store['id'],
                           **{k: store[k] for k in ['platform', 'store_name', 'site']}})
        require(len({s['erpStoreId'] for s in mapped}) == len(mapped), '不能把一个ERP店铺重复分配')
        profile = {'approvedBy': 'USER_2026-11-15', 'actorId': 'DEMO_A', 'tenantId': 'DEMO_TA', 'environment': 'sandbox',
            'sourceActorId': 1, 'sourceTenantId': 1, 'connectionId': environment().get('ERP_CONNECTION_ID'),
            'mappingVersion': 'own-erp-'+secrets.token_hex(8), 'stores': mapped, 'businessTimezone': 'Asia/Shanghai',
            'localTimezones': {w['name']: w.get('time_zone') for w in service.all(c, 'warehouses') if w.get('time_zone')},
            'tenantSharedSupply': {'approvedBy': 'USER_2026-11-15', 'sourceTenantId': 1, 'contributorStoreIds': [s['localStoreId'] for s in mapped]}}
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        temp = profile_path.with_suffix('.pending')
        temp.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding='utf8')
        temp.replace(profile_path)
        return profile

    # Register every original contract route. Unsupported behavior must return an explicit error.
    for route, ops in sorted(SPEC['paths'].items(), key=lambda x: ('{' in x[0], -len(x[0]))):
        for method, operation in ops.items():
            if method not in METHODS:
                continue
            def factory(route=route):
                async def handle(request: Request):
                    path = route
                    for k, v in request.path_params.items():
                        path = path.replace('{'+k+'}', str(v))
                    try:
                        return await endpoint(request, path)
                    except (KeyError, ValueError, TypeError) as e:
                        raise ErpError('INVALID_REQUEST', '缺少必要字段或字段格式不正确: '+str(e), 400) from None
                return handle
            app.add_api_route(route, factory(), methods=[method.upper()], name=operation.get('operationId', method+route))

    @app.api_route('/api/local/{path:path}', methods=['GET', 'POST', 'PUT', 'DELETE'])
    async def local_dispatch(request: Request):
        try:
            return await endpoint(request)
        except (KeyError, ValueError, TypeError) as e:
            raise ErpError('INVALID_REQUEST', '缺少必要字段或字段格式不正确: '+str(e), 400) from None

    app.mount('/static', StaticFiles(directory=ROOT / 'web/static'), name='static')
    return app


def root_app():
    application = create_app()
    outer = FastAPI(docs_url=None, openapi_url=None)
    @outer.get('/lingxing-erp')
    async def slash():
        return RedirectResponse('/lingxing-erp/')
    outer.mount('/lingxing-erp', application)
    outer.mount('/', application)
    return outer
