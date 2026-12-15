"""Populate only the owner's independent ERP with a coherent apparel business.

The generated origin is retained in the private batch manifest. Business documents
use ordinary names. Historical progress uses the same ERP workflows as the UI.
"""
from __future__ import annotations

import argparse
import copy
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import html
import json
from pathlib import Path
import random
import secrets
import sys

from sqlalchemy import func, insert, select, update

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from erp import extended, queries, security, service, workflows
from erp.catalog import RESOURCES
from erp.database import Database, dumps, unpack
from erp.queries import Queries
from erp.security import Security

ASOF = date(2026, 11, 16)
START = ASOF - timedelta(days=180)
BATCH = 'apparel-20261116-v1'
SALES_ORDERS = 1000
CUSTOMER_TICKETS = 60
COMPANY = '深圳澜序服饰有限公司'
BRAND = 'Lumiere Atelier'
SIZES = ['XS', 'S', 'M', 'L', 'XL']
COLORS = [('IV', '象牙白'), ('BK', '曜石黑'), ('NV', '海军蓝'), ('CA', '燕麦驼'), ('SG', '鼠尾草绿'), ('WR', '酒红')]
STYLES = [
    ('SH2601', '桑蚕丝通勤衬衫', '衬衫', '92%桑蚕丝 8%氨纶', 168, 89, 0),
    ('SH2602', '精梳棉宽松衬衫', '衬衫', '100%精梳棉', 86, 59, 0),
    ('SH2603', '法式飘带衬衫', '衬衫', '70%莱赛尔 30%棉', 109, 69, 4),
    ('SH2604', '亚麻混纺衬衫', '衬衫', '55%亚麻 45%棉', 95, 65, 6),
    ('KN2601', '美丽诺羊毛圆领衫', '针织衫', '100%美丽诺羊毛', 138, 99, 1),
    ('KN2602', '羊绒混纺开衫', '针织衫', '30%羊绒 70%羊毛', 218, 139, 3),
    ('KN2603', '细针高领针织衫', '针织衫', '80%羊毛 20%锦纶', 126, 89, 1),
    ('KN2604', '罗纹修身针织上衣', '针织衫', '65%粘纤 35%锦纶', 78, 59, 3),
    ('KN2605', '绞花羊毛背心', '针织衫', '90%羊毛 10%羊绒', 152, 109, 1),
    ('KN2606', '翻领针织套头衫', '针织衫', '70%羊毛 30%棉', 145, 99, 3),
    ('DR2601', '真丝收腰连衣裙', '连衣裙', '100%桑蚕丝', 268, 169, 4),
    ('DR2602', '醋酸缎面连衣裙', '连衣裙', '75%醋酸 25%聚酯纤维', 185, 119, 4),
    ('DR2603', '羊毛针织连衣裙', '连衣裙', '80%羊毛 20%锦纶', 238, 149, 3),
    ('DR2604', '法式裹身连衣裙', '连衣裙', '100%莱赛尔', 165, 109, 6),
    ('DR2605', '棉质衬衫连衣裙', '连衣裙', '100%棉', 128, 89, 0),
    ('DR2606', '细褶长袖连衣裙', '连衣裙', '60%粘纤 40%聚酯纤维', 175, 119, 4),
    ('CT2601', '双面羊毛大衣', '外套', '90%羊毛 10%羊绒', 428, 259, 2),
    ('CT2602', '短款通勤风衣', '外套', '65%棉 35%聚酯纤维', 238, 159, 5),
    ('CT2603', '精纺羊毛西装', '外套', '70%羊毛 30%聚酯纤维', 298, 189, 2),
    ('CT2604', '轻盈绗缝夹克', '外套', '100%锦纶', 225, 149, 5),
    ('PT2601', '垂感直筒西裤', '裤装', '65%聚酯纤维 30%粘纤 5%氨纶', 118, 79, 7),
    ('PT2602', '高腰羊毛阔腿裤', '裤装', '60%羊毛 40%聚酯纤维', 168, 109, 7),
    ('PT2603', '弹力锥形通勤裤', '裤装', '70%棉 27%锦纶 3%氨纶', 105, 75, 5),
    ('PT2604', '垂坠针织长裤', '裤装', '55%粘纤 25%锦纶 20%羊毛', 138, 89, 7),
]
SUPPLIERS = ['广州锦禾服饰有限公司', '宁波澜禾织造有限公司', '杭州云锦服装有限公司', '嘉兴慕绒针织有限公司',
             '苏州青禾丝绸有限公司', '东莞尚织服饰有限公司', '绍兴澄美纺织有限公司', '泉州朗致服装有限公司']
WAREHOUSES = [('SZ-C', '深圳中心仓', '国内仓', 'CN', 'Asia/Shanghai'),
              ('SZ-H', '深圳集货仓', '集货仓', 'CN', 'Asia/Shanghai'),
              ('LA-O', '洛杉矶海外仓', '海外仓', 'US', 'America/Los_Angeles'),
              ('US-F', '美国FBA仓', 'FBA仓', 'US', 'America/Los_Angeles')]


def at(day, hour=8):
    return datetime.combine(day, datetime.min.time(), timezone.utc).replace(hour=hour).isoformat().replace('+00:00', 'Z')


def counts(db, c):
    return {r: c.scalar(select(func.count()).select_from(db.tables[t])) for r, t in RESOURCES.items()}


class BatchQueries(Queries):
    """Transaction-local row cache, discarded before any external process reads."""
    def __init__(self, db):
        super().__init__(db)
        self.cache = {}

    def all(self, c, resource):
        if resource not in self.cache:
            self.cache[resource] = super().all(c, resource)
        return self.cache[resource]

    def create(self, c, resource, body, actor, internal=False, local=False):
        row = super().create(c, resource, body, actor, internal, local)
        if resource in self.cache:
            self.cache[resource].append(row)
        return row

    def change(self, c, resource, rid, body, actor, internal=False, local=False):
        row = super().change(c, resource, rid, body, actor, internal, local)
        if resource in self.cache:
            self.cache[resource] = [row if r['id'] == rid else r for r in self.cache[resource]]
        return row


class ApparelBatch:
    def __init__(self, db):
        self.db, self.s = db, BatchQueries(db)
        self.clock = at(START)
        self.documents, self.cases, self.missing = [], [], []
        self.orders, self.products, self.shops, self.wh, self.suppliers = [], [], [], [], []
        self.rng = random.Random(20261116)
        self.openings = {}
        self.history = []
        self.summary = {}
        self.pending_counts = []

    @contextmanager
    def historical_clock(self):
        modules = [security, service, workflows, extended, queries]
        old = [m.now for m in modules]
        try:
            for m in modules:
                m.now = lambda: self.clock
            yield
        finally:
            for m, fn in zip(modules, old):
                m.now = fn

    def create(self, resource, body, who=None):
        return self.s.create(self.c, resource, body, who or self.operator)

    def case(self, name, resource, row, expectation, **details):
        self.cases.append({'name': name, 'resource': resource, 'id': row['id'],
            'number': row.get('order_sn') or row.get('delivery_no') or row.get('sku') or row.get('plan_no') or row.get('count_no'),
            'expectation': expectation, **details})

    def doc(self, title, filename, text, resource, row, kind):
        self.documents.append({'filename': filename+'.txt', 'title': title, 'text': text,
            'sourceResource': resource, 'sourceId': row['id'], 'businessType': kind})

    def setup(self):
        sec = Security(self.db)
        self.admin = sec.account(self.c, 1)
        self.operator = sec.manage(self.c, self.admin, 'accounts', {'username': 'procurement.lin',
            'password': secrets.token_urlsafe(30), 'name': '林悦', 'department': '采购运营', 'role_id': 3})
        self.operator = sec.account(self.c, self.operator['id'])
        self.shops = [self.create('store-authorizations', {'store_name': 'Lumiere Atelier US', 'platform': 'Amazon',
            'site': 'US', 'status_text': '已授权', 'fee_rate': 0.15, 'last_checked_at': at(ASOF, 0)}),
            self.create('store-authorizations', {'store_name': 'Lumiere Atelier Online', 'platform': 'Shopify',
            'site': 'US', 'status_text': '已授权', 'fee_rate': 0.029, 'last_checked_at': at(ASOF, 0)})]
        for code, name, typ, country, zone in WAREHOUSES:
            self.wh.append(self.create('warehouses', {'warehouse_code': code, 'name': name, 'warehouse_type': typ,
                'country': country, 'time_zone': zone, 'manager': '陈嘉宁' if country == 'CN' else 'Alex Chen', 'status_text': '启用'}))
        for username, name, department in [('lin.yue', '林悦', '采购部'), ('zhou.qing', '周晴', '供应链部'),
                ('chen.jianing', '陈嘉宁', '仓储部'), ('xu.man', '许蔓', '客服部')]:
            self.create('users', {'username': username, 'name': name, 'department': department,
                'role_name': '业务负责人', 'status_text': '在职'})
        for i, name in enumerate(SUPPLIERS):
            self.suppliers.append(self.create('suppliers', {'supplier_code': f'SUP{i+1:03}', 'name': name,
                'level': 'A级' if i < 5 else 'B级', 'contact': ['梁颖', '沈宁', '赵清', '陆敏', '顾瑶', '何珊', '唐洁', '许琳'][i],
                'purchase_user': 'lin.yue', 'status_text': '合作中'}))
        for n, (style, name, category, material, cost, price, supplier) in enumerate(STYLES):
            for ci, (cc, color) in enumerate((COLORS[n % len(COLORS)], COLORS[(n+2) % len(COLORS)])):
                for si, size in enumerate(SIZES):
                    idx = len(self.products)
                    body = {'sku': f'{style}-{cc}-{size}', 'name': f'{name} {color} {size}', 'model': style,
                        'style': style, 'color': color, 'size': size, 'category': category, 'brand': BRAND,
                        'material': material, 'status': '在售', 'product_type': '服装', 'price': price, 'cost': cost,
                        'cost_currency': 'CNY', 'currency': 'USD', 'unit': '件', 'supplier_name': self.suppliers[supplier]['name'],
                        'moq': 120 if idx % 20 == 6 else 24, 'procurement_lead_days': 45 if idx % 20 == 8 else 14+n % 4*3,
                        'default_carton_qty': 24 if idx % 20 == 7 else 12,
                        'carton_length': 60, 'carton_width': 40, 'carton_height': 35, 'carton_weight': 8.4,
                        'warehouse_name': self.wh[0]['name'], 'warehouse_id': self.wh[0]['id'],
                        'origin_country': 'CN', 'customs_name': category, 'customs_price': cost,
                        'hs_code': '6204430090' if category == '连衣裙' else '6110300090' if category == '针织衫' else '6204620000' if category == '裤装' else '6206300090',
                        'qc_method': '逐批抽检', 'qc_standard': '外观、尺寸、缝制及色牢度验收',
                        'description': f'{BRAND} {name}，{color}，尺码{size}。按洗标养护。',
                        'official_attributes': {'special_attr': [7], 'custom_fields': [
                            {'character': key, 'val': str(value)} for key, value in {
                                '季节': '秋冬' if category in {'针织衫', '外套'} else '四季',
                                '胸围cm': 84+si*4, '腰围cm': 64+si*4, '尺码标准': '国际女装'}.items()]}}
                    self.products.append(self.create('products', body))
        print(dumps({'phase': 'master-data', 'products': len(self.products)}), flush=True)

    def order_specs(self):
        # A quiet SKU has a measured zero; the newest style has no prior demand history.
        eligible = [p for i, p in enumerate(self.products) if i % 20 != 4 and i < 230]
        specs = []
        for i in range(SALES_ORDERS):
            shop = i % 2
            day = START+timedelta(days=i*180//SALES_ORDERS)
            p = eligible[self.rng.randrange(len(eligible))]
            status = 'shipped'
            if i >= SALES_ORDERS-40:
                day = ASOF-timedelta(days=5-(i-(SALES_ORDERS-40))//10)
                status = ['paid', 'unpaid', 'partial', 'frozen', 'cancelled', 'shipped', 'shipped', 'shipped', 'paid', 'shipped'][i % 10]
                p = eligible[(i*7) % len(eligible)]
            elif i >= SALES_ORDERS*5//6 and i % 3 == 0:
                p = self.products[[1, 2, 6, 7][i % 4]]
            items = [{'sku': p['sku'], 'quantity': 2 if status == 'partial' else 1+(i % 13 == 0), 'unit_price': p['price']}]
            if i % 7 == 0 and status not in {'partial'}:
                q = eligible[(eligible.index(p)+3) % len(eligible)] if p in eligible else eligible[0]
                if q['sku'] != p['sku']:
                    items.append({'sku': q['sku'], 'quantity': 1, 'unit_price': q['price']})
            specs.append({'index': i, 'shop': shop, 'day': day, 'status': status, 'items': items})
        return specs

    def opening_stock(self, specs):
        shipped = Counter()
        for spec in specs:
            wid = 3 if spec['shop'] == 0 else 2
            for line in spec['items']:
                qty = 1 if spec['status'] == 'partial' else line['quantity'] if spec['status'] == 'shipped' else 0
                shipped[(spec['shop'], wid, line['sku'])] += qty
        for sid, shop in enumerate(self.shops):
            for widx, wh in enumerate(self.wh):
                lines = []
                for idx, p in enumerate(self.products):
                    if widx == 0:
                        target = 18 if idx % 20 in {0, 1, 2} else 36
                    elif widx == 1:
                        target = 24
                    else:
                        target = {0: 12, 1: 2, 2: 0, 3: 420, 4: 96, 6: 9, 7: 17, 8: 14, 9: 10, 10: 5, 11: 32, 12: 28, 13: 25}.get(idx % 20, 48)
                    if idx >= 230:
                        target = 12
                    qty = target+shipped[(sid, widx, p['sku'])]
                    self.openings[(sid, wh['id'], p['sku'])] = qty
                    lines.append({'sku': p['sku'], 'quantity': qty, 'available_qty': qty, 'defective_qty': 0})
                for chunk in range(0, len(lines), 80):
                    row = self.create('inbound-orders', {'order_sn': f'IB{START:%Y%m%d}-{sid+1}{widx+1}{chunk//80+1:02}',
                        'type': 2, 'warehouse_name': wh['name'], 'store_id': shop['id'], 'store_name': shop['store_name'],
                        'quantity': sum(x['quantity'] for x in lines[chunk:chunk+80]), 'create_time': self.clock,
                        'remark': '期初库存建账', 'item_list': lines[chunk:chunk+80]})
                    self.s.inbound(self.c, self.operator, row)
        print(dumps({'phase': 'opening-stock', 'batches': len(self.s.all(self.c, 'inventory'))}), flush=True)

    def approve(self, resource, row):
        result = self.s.workflow(self.c, self.operator, resource, row['id'], 'submit', {})
        approval = next(r for r in self.s.all(self.c, 'approvals') if r['request_no'] == result['approval_no'])
        self.s.workflow(self.c, self.admin, 'approvals', approval['id'], 'decide', {'decision': 'approve'})

    def purchases(self):
        # 48 historical purchases plus 32 current purchases, grouped by supplier.
        groups = defaultdict(list)
        for p in self.products:
            groups[p['supplier_name']].append(p)
        for n in range(80):
            sid, supplier = n % 2, self.suppliers[n % 8]
            shop = self.shops[sid]
            candidates = groups[supplier['name']]
            chosen = [candidates[(n//8*3+j) % len(candidates)] for j in range(3)]
            historical = n < 48
            day = START+timedelta(days=8+n*2) if historical else ASOF-timedelta(days=10-(n % 6))
            self.clock = at(day, 9)
            qty = 12 if historical else 48 if n % 4 else 120
            items = [{'sku': p['sku'], 'quantity': qty, 'unit_price': p['cost']} for p in chosen]
            arrival = day+timedelta(days=9) if historical else ASOF+timedelta(days=-2 if n % 7 == 0 else 3+n % 12)
            po = self.create('purchase-orders', {'order_sn': f'PO{day:%Y%m%d}-{n+1:04}',
                'supplier_name': supplier['name'], 'supplier_id': supplier['id'], 'warehouse_name': self.wh[0]['name'],
                'warehouse_id': self.wh[0]['id'], 'store_id': shop['id'], 'store_name': shop['store_name'],
                'order_time': self.clock, 'purchase_currency': 'CNY', 'purchase_user': 'lin.yue',
                'planned_arrival': at(arrival), 'tax_rate': 0, 'freight': 0, 'other_fee': 0,
                'amount': sum(i['quantity']*i['unit_price'] for i in items), 'allocation_method': '按数量',
                'qc_type': '到货质检', 'remark': '秋冬商品采购' if historical else '常销款备货', 'item_list': items})
            if not historical and n % 8 == 0:
                self.case('采购草稿待审核', 'purchase-orders', po, '核对供应商、采购员、费用与到货日后提交审批')
                continue
            if not historical and n % 8 == 1:
                self.s.workflow(self.c, self.operator, 'purchase-orders', po['id'], 'submit', {})
                self.case('ERP采购审批中', 'purchase-orders', po, 'ERP内部审批仍需由审批人办理')
                continue
            self.approve('purchase-orders', po)
            self.s.workflow(self.c, self.operator, 'purchase-orders', po['id'], 'place-order', {})
            if historical:
                self.clock = at(arrival, 10)
                self.receive(po, items, n, post=True, bad=1 if n % 9 == 0 else 0)
                self.s.workflow(self.c, self.operator, 'purchase-orders', po['id'], 'record-payment',
                    {'reference': 'PAY-'+po['order_sn'], 'currency': 'CNY', 'amount': po['amount'], 'paid_at': self.clock})
            elif n % 8 in {2, 3, 4}:
                self.clock = at(ASOF-timedelta(days=1), 10)
                actual = [{**i, 'quantity': i['quantity']//2} for i in items] if n % 8 == 2 else items
                self.receive(po, actual, n, post=n % 8 == 2, bad=2 if n % 8 == 2 else None)
            else:
                delivery = self.create('supplier-deliveries', {'delivery_no': 'DL-'+po['order_sn'],
                    'purchase_order_sn': po['order_sn'], 'supplier_name': supplier['name'], 'warehouse_name': self.wh[0]['name'],
                    'store_id': shop['id'], 'store_name': shop['store_name'], 'inspection_type': '到货检',
                    'creator': '林悦', 'total_qty': sum(i['quantity'] for i in items), 'item_list': copy.deepcopy(items)})
                self.case('送货待签收', 'supplier-deliveries', delivery, '提取签收凭证，平台审核后点击提交ERP生成待入库单')
                self.doc('供应商送货签收凭证', delivery['delivery_no'],
                    self.receipt_text(delivery, items), 'supplier-deliveries', delivery, 'SUPPLIER_RECEIPT')
                self.doc('采购入库资料', 'IN-'+delivery['delivery_no'],
                    self.receipt_text(delivery, items), 'supplier-deliveries', delivery, 'INBOUND_ORDER')
            if not historical:
                self.case('采购延期' if arrival < ASOF else '采购有效在途', 'purchase-orders', po,
                    '检查预计到货与库存缺口；不得将未签收在途计入可售库存')
        print(dumps({'phase': 'purchases', 'orders': 80}), flush=True)

    def receipt_text(self, delivery, items):
        return '\n'.join([COMPANY, '供应商送货签收记录', '业务原因：按签收凭证确认实收', '签收凭证编号：RC-'+delivery['delivery_no'],
            '采购单号：'+delivery['purchase_order_sn'], '供应商：'+delivery['supplier_name'],
            '仓库：'+delivery['warehouse_name'], 'ERP入库类型代码：1', '签收日期：'+str(ASOF-timedelta(days=1)), 'SKU\t实收数量']
            + [f"{i['sku']}\t{i['quantity']}" for i in items])

    def receive(self, po, items, n, post, bad):
        delivery = self.create('supplier-deliveries', {'delivery_no': 'DL-'+po['order_sn'],
            'purchase_order_sn': po['order_sn'], 'supplier_name': po['supplier_name'], 'warehouse_name': po['warehouse_name'],
            'store_id': po['store_id'], 'store_name': po['store_name'], 'inspection_type': '到货检',
            'creator': '陈嘉宁', 'total_qty': sum(i['quantity'] for i in items), 'item_list': copy.deepcopy(items)})
        result = self.s.workflow(self.c, self.operator, 'supplier-deliveries', delivery['id'], 'receive',
            {'item_list': [{'sku': i['sku'], 'quantity': i['quantity']} for i in items]})
        if bad is not None:
            self.s.workflow(self.c, self.operator, 'supplier-deliveries', delivery['id'], 'inspect',
                {'item_list': [{'sku': i['sku'], 'available_qty': i['quantity']-(bad if j == 0 else 0),
                    'defective_qty': bad if j == 0 else 0} for j, i in enumerate(items)]})
        if post:
            inbound = self.s.get(self.c, 'inbound-orders', result['inbound_id'])
            self.s.inbound(self.c, self.operator, inbound)
        if n >= 48:
            self.case('短收到货' if post else '签收后待质检', 'supplier-deliveries', delivery,
                '短收按实收记录；未质检待入库数量不得冒充可售库存')
            if bad is None:
                txt = '\n'.join([COMPANY, '到货质检记录', '业务原因：到货批次验收', 'SKU\t良品数\t次品数']+
                    [f"{i['sku']}\t{i['quantity']-1 if j == 0 else i['quantity']}\t{1 if j == 0 else 0}" for j, i in enumerate(items)])
                self.doc('到货质检记录', 'QC-'+delivery['delivery_no'], txt, 'supplier-deliveries', delivery, 'QUALITY_INSPECTION')

    def sales(self, specs):
        names = ['Olivia', 'Emma', 'Charlotte', 'Amelia', 'Sophia', 'Mia', 'Evelyn', 'Harper', 'Isabella', 'Ava']
        lastnames = ['Morgan', 'Hayes', 'Parker', 'Bennett', 'Collins', 'Brooks', 'Reed', 'Sullivan']
        for spec in specs:
            i, sid, day, state, items = (spec[k] for k in ['index', 'shop', 'day', 'status', 'items'])
            shop, wh = self.shops[sid], self.wh[3 if sid == 0 else 2]
            self.clock = at(day, 12)
            amount = sum(x['quantity']*x['unit_price'] for x in items)
            row = self.create('sales-orders', {'order_sn': f'SO{day:%Y%m%d}-{i+1:05}',
                'platform_order_sn': f'114-{5300000+i:07}-{7100000+i:07}' if sid == 0 else f'LA-{10001+i}',
                'platform': shop['platform'], 'store_name': shop['store_name'], 'store_id': shop['id'], 'site': shop['site'],
                'country': 'US', 'buyer': names[i % len(names)]+' '+lastnames[i % len(lastnames)],
                'order_time': self.clock, 'currency': 'USD', 'amount': amount, 'shipping_warehouse': wh['name'],
                'delivery_method': 'FBA配送' if sid == 0 else '海外仓配送', 'promised_at': at(day+timedelta(days=5)),
                'item_list': copy.deepcopy(items)})
            if state != 'unpaid':
                self.s.sales(self.c, self.operator, row['id'], 'record-payment',
                    {'reference': 'RCV-'+row['order_sn'], 'amount': amount, 'currency': 'USD', 'paid_at': self.clock})
            if state in {'shipped', 'partial'}:
                self.clock = at(day, 13)
                actual = [{'sku': x['sku'], 'quantity': 1 if state == 'partial' else x['quantity']} for x in items]
                self.s.sales(self.c, self.operator, row['id'], 'ship', {'reference': 'DS-'+row['order_sn'],
                    'carrier': 'Amazon Logistics' if sid == 0 else 'USPS', 'tracking_no': f'TBA{306000000000+i}' if sid == 0 else f'9400{710000000000000000+i}',
                    'item_list': actual})
            elif state == 'frozen':
                self.s.sales(self.c, self.operator, row['id'], 'freeze', {})
            elif state == 'cancelled':
                self.s.sales(self.c, self.operator, row['id'], 'cancel', {})
            if state == 'shipped':
                delivered = day+timedelta(days=3)
                events = [{'status': 'SHIPPED', 'occurred_at': at(day, 13), 'location': 'Los Angeles'}]
                if delivered < ASOF:
                    events.append({'status': 'DELIVERED', 'occurred_at': at(delivered, 19), 'location': 'Destination'})
                self.s.change(self.c, 'sales-orders', row['id'], {'tracking_events': events}, self.operator)
            self.orders.append(self.s.get(self.c, 'sales-orders', row['id']))
            if i >= SALES_ORDERS-40:
                self.case({'shipped': '客户订单已发货', 'partial': '客户订单部分发货', 'paid': '客户订单待发货',
                    'unpaid': '客户订单待付款', 'frozen': '客户订单已冻结', 'cancelled': '客户订单已取消'}[state],
                    'sales-orders', row, '按订单精确查询，核对付款、发货明细及物流记录')
            if (i+1) % 500 == 0:
                print(dumps({'phase': 'sales', 'completed': i+1}), flush=True)

    def aftersales(self):
        candidates = [r for r in self.orders if r.get('workflow_state') == 'shipped' and r['order_time'][:10] < str(ASOF-timedelta(days=8))]
        reasons = ['尺码偏小，申请退货', '颜色与预期不符，申请退货', '衣物缝线破损，质量退货', '款式不适合，申请退货']
        selected = candidates[-60:]
        for n, order in enumerate(selected):
            day = ASOF-timedelta(days=6-n % 4)
            self.clock = at(day, 14)
            item = order['item_list'][0]
            ret = self.s.return_create(self.c, self.operator, {'return_no': f'RT{day:%Y%m%d}-{n+1:04}',
                'order_id': order['id'], 'currency': 'USD', 'refund_amount': item['unit_price'],
                'item_list': [{'sku': item['sku'], 'quantity': 1}], 'reason': reasons[n % 4]})
            stage = n % 6
            if stage >= 1:
                self.s.returns(self.c, self.admin, ret['id'], 'authorize', {})
            if stage == 2:
                self.s.returns(self.c, self.operator, ret['id'], 'cancel', {'reason': '客户撤回退货申请'})
            if stage >= 3:
                good = 0 if n % 4 == 2 else 1
                self.s.returns(self.c, self.operator, ret['id'], 'receive',
                    {'quality_list': [{'sku': item['sku'], 'good_qty': good, 'bad_qty': 1-good}]})
            if stage >= 4:
                self.s.returns(self.c, self.operator, ret['id'], 'refund',
                    {'reference': 'RF-'+ret['return_no'], 'amount': item['unit_price'], 'currency': 'USD'})
            self.case('售后'+['待授权', '已授权待寄回', '已撤回', '已收货待退款', '已退款', '已退款'][stage],
                'sales-returns', ret, '核对原订单、退货数量、质检与本地退款凭证')
        self.clock = at(ASOF-timedelta(days=1), 16)
        for n in range(CUSTOMER_TICKETS):
            order = self.orders[-CUSTOMER_TICKETS+n]
            self.create('customer-tickets', {'ticket_no': f'CS20261115-{n+1:04}', 'platform': order['platform'],
                'store_name': order['store_name'], 'store_id': order['store_id'], 'buyer': order['buyer'],
                'order_sn': order['order_sn'], 'subject': ['咨询衣物尺码选择', '物流未更新，催促配送', '收到衣物存在缝线破损', '退货退款进度咨询', '洗涤养护方式咨询'][n % 5],
                'status_text': ['待处理', '处理中', '待回复', '已解决'][n % 4], 'owner': '许蔓', 'created_time': self.clock})
        for n in range(180):
            order = candidates[-180+n]
            p = next(p for p in self.products if p['sku'] == order['item_list'][0]['sku'])
            shop = next(s for s in self.shops if s['id'] == order['store_id'])
            listing = next(x for x in self.s.all(self.c, 'listings') if x['sku'] == p['sku'] and x['store_name'] == shop['store_name'])
            self.create('product-reviews', {'source_record_key': f'RV-{order["order_sn"]}', 'platform': order['platform'],
                'store_id': order['store_id'], 'listing_id': listing['id'], 'rating': 2 if n % 7 == 0 else 5 if n % 3 else 4,
                'title': '面料和版型反馈', 'body': ['面料柔软，通勤穿着舒适', '尺码略小，建议参考胸围选择', '衣物缝线有破损，需要改进质量', '颜色自然，剪裁利落'][n % 4],
                'business_date': str(ASOF-timedelta(days=1+n % 25)), 'visibility': 'active', 'sku': p['sku']})
        for n in range(80):
            order = candidates[-80+n]
            self.create('seller-feedback', {'source_record_key': f'FB-{order["order_sn"]}', 'platform': order['platform'],
                'store_id': order['store_id'], 'order_id': order['id'], 'rating': 2 if n % 9 == 0 else 5,
                'body': '配送延误，客服已跟进物流' if n % 9 == 0 else '包装完整，沟通及时',
                'business_date': str(ASOF-timedelta(days=1+n % 15)), 'visibility': 'active'})

    def listings(self):
        for shop in self.shops:
            for p in self.products:
                self.create('listings', {'sku': p['sku'], 'platform': shop['platform'], 'store_name': shop['store_name'],
                    'store_id': shop['id'], 'listing_id': 'LA-'+str(shop['id'])+'-'+p['sku'], 'title': p['name'],
                    'status_text': '在售', 'price': p['price'], 'stock': None})

    def warehouse_operations(self):
        self.clock = at(ASOF-timedelta(days=2), 9)
        for n in range(12):
            shop = self.shops[n % 2]
            p = self.products[40+n]
            row = self.create('outbound-orders', {'order_sn': f'TR20261114-{n+1:03}', 'warehouse_name': self.wh[0]['name'],
                'to_warehouse_name': self.wh[1]['name'], 'store_id': shop['id'], 'store_name': shop['store_name'],
                'create_time': self.clock, 'quantity': 6, 'item_list': [{'sku': p['sku'], 'quantity': 6}]})
            if n >= 4:
                self.s.outbound(self.c, self.operator, row)
            if n >= 8:
                self.s.transfer_receive(self.c, self.operator, row)
            self.case(['调拨待出库', '调拨在途待接收', '调拨已接收'][n//4], 'outbound-orders', row,
                '确认出库与调入分别过账，运输途中不能同时计入两仓可售')
            self.doc('仓库调拨指令', row['order_sn'], '\n'.join([COMPANY, '调拨出库记录',
                '仓库：'+row['warehouse_name'], '调入仓库：'+row['to_warehouse_name'],
                '业务原因：集货仓发货备货', 'SKU\t数量', f"{p['sku']}\t6"]), 'outbound-orders', row,
                'TRANSFER_RECEIVE' if 4 <= n < 8 else 'OUTBOUND_CONFIRM' if n < 4 else 'TRANSFER_ORDER')
        for n in range(12):
            shop = self.shops[n % 2]
            p = self.products[13 if n == 4 else 90+n]
            quantity = 12
            plan_day = ASOF-timedelta(days=36-(n-9) if n >= 9 else 4)
            self.clock = at(plan_day, 9)
            plan = self.create('shipping-plans', {'plan_no': f'SP{plan_day:%Y%m%d}-{n+1:03}', 'store_id': shop['id'],
                'store_name': shop['store_name'], 'warehouse_name': self.wh[1]['name'], 'channel': '美国海运快船',
                'destination': self.wh[3 if n % 2 == 0 else 2]['name'], 'shipment_id': f'FBA26LA{n+1:05}',
                'quantity': quantity, 'sku_count': 1, 'etd': str(plan_day+timedelta(days=1)), 'eta': str(plan_day+timedelta(days=27)),
                'item_list': [{'sku': p['sku'], 'quantity': quantity}]})
            if n >= 2:
                self.approve('shipping-plans', plan)
            if n >= 4:
                delivery = self.s.workflow(self.c, self.operator, 'shipping-plans', plan['id'], 'create-delivery', {})
                self.s.workflow(self.c, self.operator, 'fba-delivery-orders', delivery['id'], 'allocate', {})
                if n >= 6:
                    self.clock = at(plan_day+timedelta(days=1), 9)
                    self.s.workflow(self.c, self.operator, 'fba-delivery-orders', delivery['id'], 'dispatch',
                        {'carrier': '深圳远航国际物流有限公司', 'tracking_no': f'YH20261114{n+1:05}'})
                if n >= 9:
                    self.clock = at(ASOF-timedelta(days=1), 8)
                    received_qty = 6 if n == 9 else quantity
                    self.s.workflow(self.c, self.operator, 'fba-delivery-orders', delivery['id'], 'receive', {'quantity': received_qty})
                    received = self.create('inbound-orders', {'order_sn': 'FBA-IN-'+plan['plan_no'], 'type': 2,
                        'warehouse_name': plan['destination'], 'store_id': shop['id'], 'store_name': shop['store_name'],
                        'create_time': self.clock, 'source_reference': delivery['delivery_order_no'],
                        'remark': '货件签收后仓库实收入账', 'quantity': received_qty,
                        'item_list': [{'sku': p['sku'], 'quantity': received_qty, 'available_qty': received_qty, 'defective_qty': 0}]})
                    self.s.inbound(self.c, self.operator, received)
            shipment = self.create('shipments', {'shipment_id': plan['shipment_id'], 'shipment_name': '秋冬服装补仓',
                'shipment_type': 'FBA' if n % 2 == 0 else '海外仓', 'warehouse_name': self.wh[1]['name'],
                'destination': plan['destination'], 'store_id': shop['id'], 'store_name': shop['store_name'],
                'country': 'US', 'site': 'US', 'carrier': '深圳远航国际物流有限公司',
                'tracking_no': f'YH20261114{n+1:05}', 'logistics_channel': '美国海运快船',
                'box_count': 1, 'total_weight': 8.4, 'total_volume': 0.084,
                'expected_ship_date': plan['etd'], 'expected_arrival_date': plan['eta']})
            if n < 6:
                self.doc('物流费用账单', f'LG20261115-{n+1:03}', '\n'.join([COMPANY, '头程运费账单',
                    f'费用凭证编号：LG20261115-{n+1:03}', '往来方：深圳远航国际物流有限公司', '币种：CNY',
                    f'实际费用：{580+n*20}', '发生日期：2026-11-15', '业务原因：秋冬补仓头程运输']),
                    'shipments', shipment, 'LOGISTICS_COST')
            else:
                self.create('finance', {'reference_no': f'LG20261115-{n+1:03}', 'type': '头程运费',
                    'counterparty': '深圳远航国际物流有限公司', 'currency': 'CNY', 'amount': 580+n*20,
                    'occurred_at': self.clock, 'status_text': '已登记', 'source_reference': plan['shipment_id']})
            self.case('发货计划与物流费用', 'shipping-plans', plan, '发货计划审批、配货、发出和签收按不同阶段保留')
        # Completed count demonstrates a real variance without locking daily operations.
        self.clock = at(ASOF-timedelta(days=1), 9)
        wh = self.wh[2]
        count = self.s.count_create(self.c, self.operator, {'count_no': 'SC20261115-001', 'warehouse_id': wh['id'], 'reason': '月中循环盘点'})
        measured = [{'inventory_id': x['id'], 'good': x['quantity']-x['defective']-(1 if i == 0 else 0),
            'defective': x['defective']} for i, x in enumerate(count['snapshot']['rows'])]
        count = self.s.count_update(self.c, self.operator, count['id'], {'revision': 1, 'reason': '按货位逐件复核', 'counts': measured})
        count = self.s.count_action(self.c, self.operator, count['id'], 'submit', {'revision': count['revision'], 'reason': '提交盘点结果'})
        count = self.s.count_action(self.c, self.admin, count['id'], 'approve', {'revision': count['revision'], 'reason': '复核差异'})
        self.s.count_action(self.c, self.operator, count['id'], 'post', {'revision': count['revision'], 'reason': '盘点差异过账'})
        self.case('盘点差异已调整', 'stock-counts', count, '盘亏1件有审核与库存流水依据')

    def business_materials(self):
        self.clock = at(ASOF-timedelta(days=1), 15)
        for p in self.products:
            supplier = next(x for x in self.suppliers if x['name'] == p['supplier_name'])
            self.s.append_version(self.c, self.operator, 'supplier-quotes', {'quote_no': 'QT-'+p['sku'],
                'expected_version': 0, 'supplier_code': supplier['supplier_code'], 'sku': p['sku'], 'unit_price': p['cost'],
                'currency': 'CNY', 'minimum_quantity': p['moq'], 'lead_days': p['procurement_lead_days'],
                'effective_date': str(ASOF-timedelta(days=30)), 'remark': '秋冬供货报价'})
        for n, (channel, unit, rate, minimum) in enumerate([('美国海运快船', 'CBM', 780, 360),
                ('美国空运专线', 'KG', 42, 180), ('海外仓本地配送', 'PIECE', 4.5, 4.5)]):
            self.create('freight-rules', {'name': channel+'计价表', 'channel': channel, 'destination': 'US',
                'currency': 'USD' if unit == 'PIECE' else 'CNY', 'unit_price': rate, 'billing_unit': unit,
                'minimum_fee': minimum, 'proof': '物流供应商2026年11月报价单'})
        for n, (name, subject, body) in enumerate([
                ('订单进度回复', 'Order {{platform_order_sn}} update', 'Hello {{buyer}}, your order {{order_sn}} is being reviewed. We will share the verified progress.'),
                ('物流跟进回复', 'Delivery update for {{platform_order_sn}}', 'Hello {{buyer}}, the carrier is {{carrier}} and the tracking number is {{tracking_no}}.'),
                ('养护资料回复', '{{store_name}} garment care', 'Hello {{buyer}}, please follow the garment care label. Our team can help with SKU {{sku}}.')]):
            self.s.append_version(self.c, self.operator, 'service-templates', {'template_no': f'MSG{n+1:03}',
                'expected_version': 0, 'name': name, 'subject_template': subject, 'body_template': body,
                'language': 'en', 'status': 'active'})
        for n, po in enumerate(self.s.all(self.c, 'purchase-orders')):
            if n % 4 == 0 and po['status_text'] not in {'待提交', '待审核'}:
                created = self.s.invoices(self.c, self.operator, None, 'edit', {'invoice_no': 'CI-'+po['order_sn'],
                    'document_type': 'COMMERCIAL_INVOICE', 'source_resource': 'purchase-orders', 'source_id': po['id'],
                    'issue_date': str(ASOF-timedelta(days=1))})
                if n % 8 == 0:
                    self.s.invoices(self.c, self.operator, created['id'], 'confirm', {'expected_version': 1})
        # Ready-to-extract instructions are separate from the platform's approvals.
        for n, plan in enumerate(self.s.all(self.c, 'shipping-plans')[:4]):
            self.doc('仓库发货计划', 'FP-'+plan['plan_no'], '\n'.join([COMPANY, '发货计划资料',
                '仓库：'+plan['warehouse_name'], '运输渠道：'+plan['channel'], '目的地：'+plan['destination'],
                '预计发货日期：'+str(ASOF+timedelta(days=1)), '预计到达日期：'+str(ASOF+timedelta(days=22)),
                'SKU\t数量']+[f"{i['sku']}\t{i['quantity']}" for i in plan['item_list']]), 'shipping-plans', plan, 'SHIPPING_PLAN')
        inv = self.s.all(self.c, 'inventory')
        wh = self.wh[1]
        target = [x for x in inv if x['wid'] == wh['id']]
        txt = '\n'.join([COMPANY, '仓库循环盘点原始记录', '仓库ID：'+str(wh['id']), '业务原因：集货仓循环盘点',
            '库存批次ID\t实盘良品数\t实盘次品数']+
            [f"{x['id']}\t{x['quantity']-x['defective']}\t{x['defective']}" for x in target])
        self.documents.append({'filename': 'SC20261115-002.txt', 'title': '集货仓循环盘点记录', 'text': txt,
            'sourceResource': None, 'sourceId': None, 'businessType': 'STOCK_COUNT'})
        self.documents.append({'filename': 'WH20261115-001.txt', 'title': '仓库新增申请',
            'text': '\n'.join([COMPANY, '仓库新增申请', '仓库编码：NJ-R', '仓库名称：新泽西退货仓', '仓库类型：海外仓',
                '国家：US', '负责人：Grace Lin', '业务原因：东海岸退货接收与质检']),
            'sourceResource': None, 'sourceId': None, 'businessType': 'WAREHOUSE_CREATE'})

    def facts_and_replenishment(self):
        self.clock = at(ASOF-timedelta(days=1), 16)
        # Freeze a few pieces using an explicit inventory event, preserving the disjoint buckets.
        inventories = self.s.all(self.c, 'inventory')
        for inv in list(inventories):
            self.s.change(self.c, 'inventory', inv['id'], {'unit': '件'}, self.operator, internal=True)
        inventories = self.s.all(self.c, 'inventory')
        for inv in list(inventories):
            idx = next(i for i, p in enumerate(self.products) if p['sku'] == inv['sku'])
            if inv.get('order_sn', '').startswith('IB') and inv['wid'] == self.wh[0]['id'] and idx % 20 == 12:
                self.s.delta(self.c, self.operator, inv, 0, -5, 'inventory', inv['id'], 'FRZ-'+inv['batch_no'], operation='freeze')
                self.s.change(self.c, 'inventory', inv['id'], {'frozen': 5}, self.operator, internal=True)
        inventories = self.s.all(self.c, 'inventory')
        aggregates = defaultdict(lambda: Counter())
        for inv in inventories:
            key = (inv['store_id'], inv['wid'], inv['sku'])
            for field in ['quantity', 'available', 'reserved', 'frozen', 'defective', 'unavailable_other']:
                aggregates[key][field] += inv[field]
        month = ASOF.replace(day=1)
        periods = [(START, ASOF), (month, ASOF), (ASOF-timedelta(days=29), ASOF), (month, ASOF-timedelta(days=1))]
        ledger = [unpack(x) for x in self.c.execute(select(self.db.tables['stock_ledger']).order_by(self.db.tables['stock_ledger'].c.id)).mappings()]
        inv_by_id = {x['id']: x for x in inventories}
        ledger_groups = defaultdict(list)
        for entry in ledger:
            r = inv_by_id[entry['inventory_id']]
            ledger_groups[(r['store_id'], r['wid'], r['sku'])].append(entry)
        for position, (key, stock) in enumerate(aggregates.items(), 1):
            if position % 480 == 0:
                print(dumps({'phase': 'business-facts', 'storeWarehouseSkus': position}), flush=True)
            sid, wid, sku = key
            idx = next(i for i, p in enumerate(self.products) if p['sku'] == sku)
            base = {'sku': sku, 'store_id': sid, 'warehouse_id': wid, 'unit': '件'}
            related = [r for r in self.orders if r['store_id'] == sid and r['shipping_warehouse'] == next(w['name'] for w in self.wh if w['id'] == wid)
                       and any(i['sku'] == sku for i in r['item_list'])]
            if idx < 230:
                for begin, end in periods:
                    sold, demand = 0, 0
                    for order in related:
                        if not str(begin) <= order['order_time'][:10] <= str(end) or order.get('workflow_state') == 'cancelled':
                            continue
                        for line in order['item_list']:
                            if line['sku'] == sku:
                                shipped = int(line.get('shipped_qty', 0))
                                sold += shipped
                                demand += line['quantity']-shipped
                    self.create('agent-facts', {**base, 'kind': 'sales', 'period_start': str(begin), 'period_end': str(end),
                        'sold_qty': sold, 'open_demand_qty': demand, 'proof': f'销售订单及逐单发货记录汇总 {begin} 至 {end}'})
            inspected = sum(i['quantity'] for r in self.s.all(self.c, 'inbound-orders') if r.get('store_id') == sid and r['warehouse_name'] == next(w['name'] for w in self.wh if w['id'] == wid)
                            and r['status_text'] == '已入库' for i in r.get('item_list') or [] if i['sku'] == sku)
            bad = sum(i.get('defective_qty', 0) for r in self.s.all(self.c, 'inbound-orders') if r.get('store_id') == sid and r['warehouse_name'] == next(w['name'] for w in self.wh if w['id'] == wid)
                      and r['status_text'] == '已入库' for i in r.get('item_list') or [] if i['sku'] == sku)
            hold = idx == 11 and sid == self.shops[0]['id'] and wid == self.wh[0]['id']
            self.create('agent-facts', {**base, 'kind': 'quality', 'inspected_qty': inspected, 'defective_qty': bad,
                'blocked': hold, 'as_of': self.clock, 'proof': '质量复核单QH20261115-001：缝线强度待复核，暂停采购'
                if hold else '已过账入库单逐SKU良次品明细汇总'})
            entries = ledger_groups[key]
            incoming = [e for e in entries if e['delta_available'] > 0 and e['resource'] == 'inbound-orders' and not e['order_sn'].startswith('IB')]
            for e in incoming:
                self.create('agent-facts', {**base, 'kind': 'inbounds', 'quantity': e['delta_available'], 'occurred_at': e['created_at'],
                    'status': 'POSTED', 'proof': '库存流水 '+str(e['id'])+' 可售入库量'})
            if not incoming:
                self.create('agent-facts', {**base, 'kind': 'inbounds', 'quantity': 0, 'occurred_at': self.clock,
                    'status': 'POSTED', 'proof': '逐店仓SKU入库流水核对，本期间无新增可售入库'})
            lost = [e for e in entries if e['delta_quantity'] < 0 and e['resource'] == 'stock-counts']
            for e in lost:
                self.create('agent-facts', {**base, 'kind': 'losses', 'quantity': -e['delta_quantity'], 'occurred_at': e['created_at'],
                    'status': 'CONFIRMED', 'proof': '已审核盘点差异流水 '+str(e['id'])})
            if not lost:
                self.create('agent-facts', {**base, 'kind': 'losses', 'quantity': 0, 'occurred_at': self.clock,
                    'status': 'CONFIRMED', 'proof': '盘点与报损资料核对，无已确认损耗'})
            for begin in {x[0] for x in periods}:
                cutoff = at(begin, 0)
                before = [e for e in entries if e['created_at'] < cutoff or e['order_sn'].startswith('IB')]
                self.create('agent-facts', {**base, 'kind': 'history', 'stock': sum(e['delta_quantity'] for e in before),
                    'available': sum(e['delta_available'] for e in before), 'as_of': str(begin),
                    'proof': '期初时点前库存流水累计，含建账余额'})
            for end in (ASOF-timedelta(days=1), ASOF):
                self.create('agent-facts', {**base, 'kind': 'history', 'stock': stock['quantity'], 'available': stock['available'],
                    'as_of': str(end), 'proof': '业务截止日最新库存流水余额'})
            pending = self.s.open_supply(self.c, self.admin, {'store_id': str(sid), 'warehouse_id': str(wid), 'sku': sku})['items']
            future = []
            for transfer in self.c.execute(select(self.db.tables['stock_transfers'])).mappings():
                if transfer['state'] != 'in_transit' or transfer['destination_id'] != wid:
                    continue
                source = self.s.get(self.c, 'outbound-orders', transfer['record_id'])
                if source.get('store_id') == sid:
                    future.extend({'quantity': i['quantity'], 'eta': at(ASOF+timedelta(days=1)), 'proof': '调拨单 '+source['order_sn']} for i in source['item_list'] if i['sku'] == sku)
            for delivery in self.s.all(self.c, 'fba-delivery-orders'):
                if delivery.get('store_id') != sid or delivery.get('destination') != next(w['name'] for w in self.wh if w['id'] == wid):
                    continue
                plan = next(p for p in self.s.all(self.c, 'shipping-plans') if p['plan_no'] == delivery['plan_no'])
                for i in delivery.get('item_list') or []:
                    if i['sku'] == sku and i.get('shipped_qty', 0) > i.get('received_qty', 0):
                        future.append({'quantity': i['shipped_qty']-i['received_qty'], 'eta': plan['eta'], 'proof': '已发出货件 '+delivery['delivery_order_no']})
            if pending or future:
                for supply in pending:
                    self.create('agent-facts', {**base, 'kind': 'arrivals', 'quantity': supply['pending_qty'], 'eta': supply['eta'],
                        'status': 'CONFIRMED', 'proof': '采购单 '+str(supply['purchase_id'])+' 剩余未收数量'})
                for supply in future:
                    self.create('agent-facts', {**base, 'kind': 'arrivals', 'quantity': supply['quantity'], 'eta': supply['eta'],
                        'status': 'IN_TRANSIT', 'proof': supply['proof']})
            else:
                self.create('agent-facts', {**base, 'kind': 'arrivals', 'quantity': 0, 'eta': None,
                    'status': 'COMPLETED', 'proof': '逐店仓SKU采购、调拨与发货记录核对，无未完结在途'})
            # Explicit evidence of enumeration; never assert a numeric value solely from this declaration.
            self.c.execute(insert(self.db.coverage).values(data=dumps({'resource': 'open-supply', **base,
                'complete': True, 'proof': '本批次采购单及收货单全量关联核对', 'confirmed_at': self.clock, 'actor': self.admin['username']})))
        for idx, p in enumerate(self.products):
            for sid, shop in enumerate(self.shops):
                relevant = [r for r in self.orders if r['store_id'] == shop['id'] and r['order_time'][:10] >= str(ASOF-timedelta(days=30))]
                sold = sum(i.get('shipped_qty', 0) for r in relevant for i in r['item_list'] if i['sku'] == p['sku'])
                daily = round(sold/30, 4) if idx < 230 else None
                safety = None if idx % 20 == 17 else 7
                self.create('replenishment', {'recommendation_no': f'RP20261116-{sid+1}{idx+1:04}', 'sku': p['sku'],
                    'store_name': shop['store_name'], 'store_id': shop['id'], 'warehouse_id': self.wh[0]['id'],
                    'daily_sales': daily, 'safety_days': safety, 'lead_days': None if idx == 16 else p['procurement_lead_days'],
                    'moq': p['moq'], 'suggested_qty': None, 'status_text': '待分析', 'generated_at': self.clock,
                    'replenishment_mode': '按需求补货', 'purchase_frequency': 7})
        # Current master gaps remain null in both database and API.
        for idx, field, label in [(14, 'default_carton_qty', '箱规'), (15, 'cost', '采购成本'), (16, 'procurement_lead_days', '采购交期')]:
            p = self.products[idx]
            self.s.change(self.c, 'products', p['id'], {field: None}, self.operator)
            self.missing.append({'resource': 'products', 'id': p['id'], 'sku': p['sku'], 'field': field, 'label': label})
            self.case('主数据待人工补齐：'+label, 'products', p, '显示未知，平台人工填写后再审批与提交')
        for idx in [0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 12, 13, 17, 230]:
            p = self.products[idx]
            self.case(['常规补货', '紧急低库存', '明确零库存', '库存充足', '明确零销量', '起订量约束', '整箱约束',
                '长采购交期', '有效在途核对', '延期到货核对', '冻结库存', '预占库存', '安全天数待补齐', '新品销量未知']
                [[0,1,2,3,4,6,7,8,9,10,12,13,17,230].index(idx)], 'products', p,
                '按所选店铺与仓库核对事实，依据完整性生成建议或待补齐项')
        self.case('质量复核暂停采购', 'products', self.products[11], '质量复核未解除时暂停采购执行',
            storeId=self.shops[0]['id'], warehouseId=self.wh[0]['id'], reference='QH20261115-001')

    def validate(self):
        s = Queries(self.db)
        products, inv = s.all(self.c, 'products'), s.all(self.c, 'inventory')
        ledgers = [unpack(r) for r in self.c.execute(select(self.db.tables['stock_ledger']).order_by(self.db.tables['stock_ledger'].c.id)).mappings()]
        by_inventory = defaultdict(list)
        for r in ledgers:
            by_inventory[r['inventory_id']].append(r)
        for row in inv:
            assert row['quantity'] == sum(row[k] for k in ['available', 'reserved', 'frozen', 'defective', 'unavailable_other']), ('BUCKET_CONSERVATION', row['id'])
            chain = by_inventory[row['id']]
            assert chain, ('MISSING_LEDGER', row['id'])
            assert chain[0]['before_quantity'] == 0
            for a, b in zip(chain, chain[1:]):
                assert a['after_quantity'] == b['before_quantity'] and a['after_available'] == b['before_available']
            assert chain[-1]['after_quantity'] == row['quantity'] and chain[-1]['after_available'] == row['available']
        for row in s.all(self.c, 'sales-orders')+s.all(self.c, 'purchase-orders'):
            assert Decimal(str(row['amount'])) == sum(Decimal(str(i['quantity']))*Decimal(str(i['unit_price'])) for i in row['item_list'])
            assert row['order_time'][:10] <= str(ASOF)
        for p in products:
            assert p['style'] and p['color'] and p['size'] in SIZES
        assert len(products) == 240 and len({p['style'] for p in products}) == 24
        assert len(s.all(self.c, 'sales-orders')) == SALES_ORDERS
        assert len(s.all(self.c, 'customer-tickets')) == CUSTOMER_TICKETS
        for r in self.missing:
            assert s.get(self.c, r['resource'], r['id'])[r['field']] is None
        latest_time = datetime.now(timezone.utc)
        assert all(datetime.fromisoformat(x['created_at'].replace('Z', '+00:00')) <= latest_time for x in ledgers)
        forbidden = ('测试', '教学', 'fixture', 'demo', 'test supplier', 'test warehouse')
        for resource in RESOURCES:
            if resource == 'audit-logs':
                continue
            for row in s.all(self.c, resource):
                text = dumps(row).casefold()
                assert not any(w in text for w in forbidden), ('BUSINESS_LABEL', resource, row['id'])
        self.summary = {'batch': BATCH, 'origin': 'generated-owner-business-scenario', 'company': COMPANY,
            'businessDate': str(ASOF), 'historyStart': str(START), 'historyEnd': str(ASOF-timedelta(days=1)),
            'counts': counts(self.db, self.c), 'stockLedgerRows': len(ledgers), 'scenarioCases': len(self.cases),
            'sourceDocuments': len(self.documents), 'missingMasterFields': self.missing,
            'checks': {'inventoryBuckets': True, 'inventoryLedgerChain': True, 'orderAmounts': True,
                'variantStructure': True, 'zeroAndUnknown': True, 'businessLabels': True, 'actualDatesNotInFuture': True},
            'teachingErpRequests': 0, 'platformApprovalsAutoExecuted': 0}
        return self.summary

    def run(self, c):
        self.c = c
        self.setup()
        specs = self.order_specs()
        self.opening_stock(specs)
        self.purchases()
        self.listings()
        self.sales(specs)
        self.aftersales()
        self.warehouse_operations()
        self.business_materials()
        self.facts_and_replenishment()
        return self.validate()

    def write_artifacts(self, output):
        output.mkdir(parents=True, exist_ok=True)
        (output/'documents').mkdir(exist_ok=True)
        for d in self.documents:
            (output/'documents'/d['filename']).write_text(d['text']+'\n', encoding='utf8')
        (output/'manifest.json').write_text(json.dumps(self.summary, ensure_ascii=False, indent=2), encoding='utf8')
        (output/'scenarios.json').write_text(json.dumps(self.cases, ensure_ascii=False, indent=2), encoding='utf8')
        (output/'documents.json').write_text(json.dumps([{k:v for k,v in d.items() if k != 'text'} for d in self.documents], ensure_ascii=False, indent=2), encoding='utf8')
        rows = ''.join('<tr><td>'+html.escape(x['name'])+'</td><td>'+html.escape(str(x['number'] or x['id']))+'</td><td>'+html.escape(x['resource'])+'</td><td>'+html.escape(x['expectation'])+'</td></tr>' for x in self.cases)
        docs = ''.join('<li><a href="documents/'+html.escape(d['filename'])+'">'+html.escape(d['title']+' · '+d['filename'])+'</a></li>' for d in self.documents)
        page = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>澜序服饰业务场景索引</title>
<style>body{{font:16px/1.6 "Microsoft YaHei",sans-serif;margin:32px auto;max-width:1200px;padding:0 24px;color:#203042;background:#f5f7fa}}table{{border-collapse:collapse;width:100%;background:white}}td,th{{padding:10px;border:1px solid #d9e1e8;text-align:left}}a{{color:#176b9c}}h1{{font-size:28px}}.card{{background:white;padding:20px;margin:20px 0;border-radius:12px}}</style>
<h1>{COMPANY} · 业务场景索引</h1><p>业务基准日：{ASOF}。先生成草稿，人工补齐并审批，再点击“提交 ERP”。</p>
<div class="card"><a href="http://127.0.0.1:8020/lingxing-erp/">ERP 工作台</a> · <a href="http://127.0.0.1:8020/lingxing-erp/manage">资料与缺失字段</a> · <a href="http://127.0.0.1:8015/workbench/replenishment">补货平台</a></div>
<h2>业务案例</h2><table><tr><th>场景</th><th>单号 / SKU</th><th>来源资源</th><th>办理与核对</th></tr>{rows}</table><h2>可提取的业务材料</h2><ul>{docs}</ul></html>'''
        (output/'index.html').write_text(page, encoding='utf8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if not args.apply and not args.check:
        print(dumps({'batch': BATCH, 'company': COMPANY, 'businessDate': str(ASOF), 'styles': 24, 'skus': 240,
            'salesOrders': SALES_ORDERS, 'customerTickets': CUSTOMER_TICKETS, 'purchaseOrders': 80, 'writes': 0}))
        return
    output = ROOT/'var'/'apparel'/BATCH
    db = Database() if args.apply else Database('sqlite:///:memory:')
    if args.apply:
        assert (db.engine.url.host, db.engine.url.port, db.engine.url.database) == ('127.0.0.1', 13310, 'agent_erp')
    else:
        Security(db).bootstrap()
    with db.transaction() as c:
        db.lock(c)
        previous = c.execute(select(db.exports).where(db.exports.c.id == BATCH)).mappings().first()
        if previous:
            print(dumps({'batch': BATCH, 'alreadyApplied': True, 'summary': json.loads(previous['data'])['summary']}))
            return
        before = counts(db, c)
        assert all(v == 0 for v in before.values()), 'INITIAL_BUSINESS_DATABASE_MUST_BE_EMPTY'
        batch = ApparelBatch(db)
        with batch.historical_clock():
            report = batch.run(c)
        if args.apply:
            c.execute(insert(db.exports).values(id=BATCH, data=dumps({'summary': report, 'beforeCounts': before,
                'operatorAccountId': batch.operator['id'], 'cases': batch.cases}), created_at=security.now()))
    batch.write_artifacts(output if args.apply else ROOT/'var'/'apparel-preview'/BATCH)
    print(dumps({'committed': args.apply, **report}), flush=True)


if __name__ == '__main__':
    main()
