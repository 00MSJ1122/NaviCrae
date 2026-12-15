"""Resolve literal product and order mentions against the authorized source catalog."""

import re
import unicodedata

from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.integrations.inventory import (
    combine_bundles, load_bundles, selected_stores, verify_inventory_origin,
)


def mentioned(value, question):
    if not isinstance(value, str) or not value.strip():
        return False
    value = unicodedata.normalize('NFKC', value).casefold().strip()
    text = unicodedata.normalize('NFKC', question).casefold()
    return bool(re.search(r'(?<![a-z0-9_./-])' + re.escape(value) + r'(?![a-z0-9_./-])', text))


async def resolve_catalog(c, scope, slots, question):
    ids = selected_stores(c, scope, [slots.store_id] if slots.store_id else [])
    try:
        values, _ = load_bundles(c, scope, ids)
        await verify_inventory_origin(c, scope, values)
    except HubError as error:
        if error.status == 403:
            raise
        return None, []
    bundle = combine_bundles(values)
    products = bundle['resources'].get('products', {}).get('records', [])
    latest = re.split(r'补充：|更正为：|本次追问：', question)[-1]
    if not slots.warehouse or slots.sources.get('warehouse') == 'EXPLICIT_LABEL':
        warehouses = [w for w in bundle['resources'].get('warehouses', {}).get('records', [])
                      if (not slots.warehouse and (mentioned(w.get('name'), question) or mentioned(w.get('id'), question)))
                      or slots.warehouse and slots.warehouse.casefold() in {
                          str(w.get('id') or '').casefold(), str(w.get('name') or '').casefold()}]
        if len(warehouses) == 1:
            slots.warehouse = warehouses[0]['id']
            slots.sources['warehouse'] = 'AUTHORIZED_CATALOG_MATCH'
    if slots.all_products:
        slots.sku = None
        slots.sources.pop('sku', None)
        return bundle, products
    exact = [p for p in products if mentioned(p.get('sku'), latest)]
    if not exact:
        exact = [p for p in products if mentioned(p.get('sku'), question)]
    if exact and slots.sources.get('sku') == 'CONVERSATION_CONTEXT':
        slots.sku = None
        slots.sources.pop('sku', None)
    matches = exact or [p for p in products if any(mentioned(p.get(k), question)
                       for k in ('productName', 'variantName', 'productId'))]
    # Explicit color / size narrows a named product only when a catalog value is present.
    for field in ('color', 'size'):
        narrowed = [p for p in matches if mentioned(p.get(field), latest)]
        if not narrowed:
            narrowed = [p for p in matches if mentioned(p.get(field), question)]
        if narrowed:
            matches = narrowed
    unique = {p['sku']: p for p in matches}
    if slots.sku:
        unique = {p['sku']: p for p in products if p['sku'].casefold() == slots.sku.casefold()}
    if len(unique) == 1:
        slots.sku = next(iter(unique))
        slots.sources['sku'] = 'AUTHORIZED_CATALOG_MATCH'
    return bundle, list(unique.values())


def erp_policy_request(c, scope, classification, question):
    """Use the exact, current captured order context; never infer policy defaults."""
    if c.settings.source_mode != 'erp-readonly' or classification.route != 'RETURN_GUIDANCE':
        return None
    from datetime import timedelta
    from sqlalchemy import select
    from commerce_hub.foundation.clock import iso, parse_time
    from commerce_hub.foundation.identity import CurrentAccess
    from commerce_hub.infrastructure.mysql import FactRecord
    from commerce_hub.modules.integrations.erp_connection import erp_system
    from commerce_hub.modules.integrations.source_config import describe_source

    with c.db.uow() as session:
        CurrentAccess(c.db).check(scope.to_wire(), session)
        facts = list(session.scalars(select(FactRecord).where(
            FactRecord.tenant_id == scope.tenant_id, FactRecord.environment == scope.environment,
            FactRecord.store_id == classification.slots.store_id,
            FactRecord.source_system == erp_system(c.settings), FactRecord.kind == 'ORDER',
            FactRecord.revoked.is_(False))))
    defaults = {'parameters': {}}
    info = describe_source(c, scope, facts, defaults)
    order_number = classification.slots.order_number
    if order_number:
        matches = [x for x in info['captures'] if order_number.casefold() in
                   {str(x.get('orderNumber') or '').casefold(), x['sourceId'].casefold()}]
    else:
        matches = [x for x in info['captures'] if mentioned(x.get('orderNumber'), question) or mentioned(x['sourceId'], question)]
    capture = matches[0] if len(matches) == 1 else None
    if not capture:
        return None
    classification.slots.order_number = capture.get('orderNumber') or capture['sourceId']
    classification.slots.sources['order_number'] = 'AUTHORIZED_ORDER_MATCH'
    if not capture.get('marketplace') or not capture.get('country'):
        return None
    end = parse_time(capture['captureCompletedAt'])
    return {'scenario': 'CX_KNOWLEDGE', 'window': {'from': iso(end - timedelta(days=30)), 'to': iso(end)},
            'asOf': iso(end), 'currency': 'USD', 'businessTimezone': 'UTC', 'skuIds': [],
            'parameters': {'intent': 'RETURN_GUIDANCE', 'purpose': 'ORDER_ASSESSMENT', 'question': question,
                'marketplace': capture['marketplace'], 'jurisdictionCountry': capture['country'],
                'jurisdictionRegion': None, 'productCategory': capture['productCategory'] or 'UNKNOWN',
                'subjectOrderId': capture['sourceId'], 'language': 'zh-CN', 'audience': 'INTERNAL_ONLY'}}
