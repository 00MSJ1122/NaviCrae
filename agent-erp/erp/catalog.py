"""Versioned teaching contract and structural catalog; contains no business rows."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / 'contracts/teaching-openapi.json').read_text('utf8'))
CATALOG = json.loads((ROOT / 'contracts/table-catalog.json').read_text('utf8'))
# The supplied field export omits the business personnel resource advertised by OpenAPI.
# Personnel are distinct from authentication accounts and are never seeded from the teacher.
CATALOG['users'] = [{'name': 'id', 'type': 'INTEGER', 'pk': 1, 'required': True, 'originalDefault': ''}] + [
    {'name': key, 'type': 'TEXT', 'pk': 0, 'required': False, 'originalDefault': ''}
    for key in SPEC['components']['schemas']['Resource_users_Write']['properties']]
RESOURCES = {name[9:-6].replace('_', '-'): name[9:-6]
             for name in SPEC['components']['schemas'] if name.startswith('Resource_') and name.endswith('_Write')}
RESOURCES.update({'audit-logs': 'audit_log', 'stock-counts': 'stock_counts',
                  'sales-returns': 'sales_returns', 'purchase-amendments': 'purchase_amendments',
                  'supplier-quotes': 'supplier_quote_versions', 'exchange-rates': 'exchange_rate_versions',
                  'sales-policies': 'sales_policy_versions', 'sales-targets': 'sales_target_versions',
                  'service-templates': 'service_template_versions', 'commercial-invoices': 'commercial_invoices'})
# Apparel variants retain their style, colour and size as explicit source fields.
SPEC['components']['schemas']['Resource_products_Write']['properties'].update({
    name: {'type': 'string', 'nullable': True} for name in ('style', 'color', 'size')})
for table in ('product_reviews', 'seller_feedback', 'ad_traffic_facts'):
    resource = table.replace('_', '-')
    RESOURCES[resource] = table
    properties = {f['name']: {'type': 'integer' if f['type'] == 'INTEGER' else 'number' if f['type'] in {'NUMERIC', 'REAL'} else 'string', 'nullable': True}
                  for f in CATALOG[table] if not f['pk']}
    if table == 'product_reviews':
        properties['sku'] = {'type': 'string', 'nullable': True}
    SPEC['components']['schemas']['Resource_'+table+'_Write'] = {'type': 'object', 'minProperties': 1, 'properties': properties, 'additionalProperties': False}
    for path in ['/api/v1/'+resource, '/api/v1/'+resource+'/{id}']:
        SPEC['paths'][path] = {method: {} for method in (['get', 'post'] if '{id}' not in path else ['get', 'put', 'delete'])}
# Explicit facts entered by the owner complete evidence unavailable in the teaching contract.
# No row or numerical value is generated automatically.
EXTRA_RESOURCES = {
    'agent-facts': {'name': 'Agent补充事实', 'properties': {
        'kind': {'type': 'string', 'enum': ['sales', 'arrivals', 'losses', 'history', 'inbounds', 'quality']},
        'sku': {'type': 'string'}, 'store_id': {'type': 'integer'}, 'warehouse_id': {'type': 'integer'},
        'period_start': {'type': 'string', 'nullable': True}, 'period_end': {'type': 'string', 'nullable': True},
        'as_of': {'type': 'string', 'nullable': True}, 'occurred_at': {'type': 'string', 'nullable': True},
        'quantity': {'type': 'number', 'nullable': True}, 'stock': {'type': 'number', 'nullable': True},
        'available': {'type': 'number', 'nullable': True}, 'sold_qty': {'type': 'number', 'nullable': True},
        'open_demand_qty': {'type': 'number', 'nullable': True}, 'inspected_qty': {'type': 'number', 'nullable': True},
        'defective_qty': {'type': 'number', 'nullable': True}, 'blocked': {'type': 'boolean', 'nullable': True},
        'eta': {'type': 'string', 'nullable': True}, 'status': {'type': 'string', 'nullable': True},
        'unit': {'type': 'string', 'nullable': True}, 'proof': {'type': 'string'}},
        'required': ['kind', 'sku', 'store_id', 'warehouse_id', 'proof']},
    'freight-rules': {'name': '运费计价规则', 'properties': {
        'name': {'type': 'string'}, 'channel': {'type': 'string'}, 'destination': {'type': 'string'},
        'currency': {'type': 'string'}, 'unit_price': {'type': 'number'}, 'billing_unit': {'type': 'string', 'enum': ['KG', 'CBM', 'PIECE']},
        'minimum_fee': {'type': 'number'}, 'proof': {'type': 'string'}},
        'required': ['name', 'channel', 'destination', 'currency', 'unit_price', 'billing_unit', 'minimum_fee', 'proof']}}
# Native workspace fields remain editable through the ERP contract and maintenance form.
for table, properties in {
    'sales_orders': {
        'promised_ship_at': {'type': 'string', 'format': 'date-time', 'nullable': True},
        'promised_delivery_at': {'type': 'string', 'format': 'date-time', 'nullable': True},
        'allocated_qty': {'type': 'integer', 'minimum': 0, 'nullable': True},
        'field_proof': {'type': 'string', 'nullable': True}},
    'inbound_orders': {'actual_received_at': {'type': 'string', 'format': 'date-time', 'nullable': True}},
    'outbound_orders': {'actual_shipped_at': {'type': 'string', 'format': 'date-time', 'nullable': True}},
    'purchase_orders': {'previous_eta': {'type': 'string', 'format': 'date-time', 'nullable': True},
                        'required_documents': {'type': 'array', 'items': {'type': 'string'}, 'nullable': True}},
}.items():
    SPEC['components']['schemas']['Resource_'+table+'_Write']['properties'].update(properties)
    names = {f['name'] for f in CATALOG[table]}
    CATALOG[table] += [{'name': key, 'type': 'INTEGER' if prop['type'] == 'integer' else 'TEXT', 'pk': 0}
                       for key, prop in properties.items() if key not in names]

_scope = {'store_id': {'type': 'integer'}, 'sku': {'type': 'string'}, 'proof': {'type': 'string'}}
EXTRA_RESOURCES.update({
    'transport-events': {'name': '采购物流节点', 'properties': {**_scope,
        'purchase_id': {'type': 'integer'}, 'warehouse_id': {'type': 'integer'},
        'node': {'type': 'string'}, 'occurred_at': {'type': 'string', 'format': 'date-time'},
        'eta': {'type': 'string', 'format': 'date-time'}},
        'required': ['store_id', 'sku', 'purchase_id', 'node', 'occurred_at', 'eta', 'proof']},
    'order-allocations': {'name': '订单配货明细', 'properties': {**_scope,
        'order_id': {'type': 'integer'}, 'warehouse_id': {'type': 'integer'},
        'quantity': {'type': 'integer', 'minimum': 0}, 'status': {'type': 'string'},
        'allocated_at': {'type': 'string', 'format': 'date-time', 'nullable': True}},
        'required': ['store_id', 'sku', 'order_id', 'warehouse_id', 'quantity', 'status', 'proof']},
    'delivery-events': {'name': '客户包裹物流事件', 'properties': {**_scope,
        'order_id': {'type': 'integer'}, 'outbound_id': {'type': 'integer'},
        'quantity': {'type': 'integer', 'minimum': 0},
        'status': {'type': 'string', 'enum': ['SHIPPED', 'IN_TRANSIT', 'DELIVERED', 'EXCEPTION', 'RETURNED']},
        'occurred_at': {'type': 'string', 'format': 'date-time'},
        'tracking_no': {'type': 'string'}, 'reference': {'type': 'string'}},
        'required': ['store_id', 'sku', 'order_id', 'outbound_id', 'quantity', 'status', 'occurred_at', 'tracking_no', 'reference', 'proof']},
    'quality-cohorts': {'name': '成熟订单质量统计', 'properties': {**_scope,
        'period_from': {'type': 'string', 'format': 'date-time'},
        'period_to': {'type': 'string', 'format': 'date-time'},
        'mature_at': {'type': 'string', 'format': 'date-time'}, 'definition_id': {'type': 'string'},
        'matured_orders': {'type': 'integer', 'minimum': 1},
        'quality_complaints': {'type': 'integer', 'minimum': 0}},
        'required': ['store_id', 'sku', 'period_from', 'period_to', 'mature_at', 'definition_id', 'matured_orders', 'quality_complaints', 'proof']},
})

for resource, definition in EXTRA_RESOURCES.items():
    table = 'local_'+resource.replace('-', '_')
    RESOURCES[resource] = table
    schema = {'type': 'object', 'additionalProperties': False, 'minProperties': 1, 'properties': definition['properties']}
    SPEC['components']['schemas']['Resource_'+resource.replace('-', '_')+'_Write'] = schema
    CATALOG[table] = [{'name': 'id', 'type': 'INTEGER', 'pk': 1}] + [
        {'name': key, 'type': 'INTEGER' if prop['type'] in {'integer', 'boolean'} else 'REAL' if prop['type'] == 'number' else 'TEXT', 'pk': 0}
        for key, prop in definition['properties'].items()]
    for path in ['/api/v1/'+resource, '/api/v1/'+resource+'/{id}']:
        SPEC['paths'][path] = {method: {} for method in (['get', 'post'] if '{id}' not in path else ['get', 'put', 'delete'])}
SPEC['paths']['/api/v1/agent-coverage'] = {'get': {}}
SPEC['paths']['/api/v1/open-supply'] = {'get': {}}
JSON_FIELDS = {'extra', 'item_list', 'official_attributes', 'economics', 'fba_workflow', 'scope',
               'permissions', 'snapshot', 'counts', 'post_snapshot', 'inspection_json', 'original',
               'proposed', 'definition', 'quality_list', 'payload', 'attributes', 'allocation',
               'required_documents', 'lines', 'events', 'refund_view', 'data', 'record', 'totals', 'metadata_json'}
READONLY = {'id', 'tenant_id', 'created_at', 'updated_at', '_version'}
WORKFLOW_FIELDS = {
    'purchase-orders': {'status_text', 'received_qty', 'pending_qty', 'payment_status'},
    'sales-orders': {'status_text', 'payment_status', 'fulfillment_status', 'refund_status'},
    'shipping-plans': {'status_text', 'approval_status', 'locked_quantity'},
    'fba-delivery-orders': {'status_text', 'shipped_qty', 'received_qty', 'shipped_at', 'received_at'},
    'supplier-deliveries': {'status_text', 'received_qty', 'qc_status'},
}


def resolve(schema):
    if '$ref' in schema:
        return resolve(SPEC['components']['schemas'][schema['$ref'].split('/')[-1]])
    return schema


def write_schema(resource):
    return SPEC['components']['schemas'].get('Resource_' + resource.replace('-', '_') + '_Write', {})


def validation_schema(value):
    """OpenAPI nullable is not standard JSON Schema; preserve explicit unknowns."""
    if isinstance(value, list):
        return [validation_schema(x) for x in value]
    if not isinstance(value, dict):
        return value
    if '$ref' in value:
        return validation_schema(resolve(value))
    out = {k: validation_schema(v) for k, v in value.items() if k not in {'nullable', 'default'}}
    if isinstance(out.get('type'), str) and (value.get('nullable') or out.get('type') in {'number', 'integer'}):
        out['type'] = [out['type'], 'null']
    return out
