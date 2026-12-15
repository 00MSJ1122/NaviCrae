"""Context is rebuilt from authorized requests, never from browser supplied history."""
import re

from commerce_hub.contracts.assistant import AssistantSlots
from commerce_hub.modules.assistant.context import mentioned


def store_choices(c, scope):
    choices = [{'id': sid, 'name': sid, 'aliases': [sid]} for sid in scope.store_ids]
    if c.settings.operations_source_mode == 'erp-readonly':
        from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile
        profile = load_operations_profile()
        if (profile.get('actorId'), profile.get('tenantId'), profile.get('environment')) != (
                scope.actor_id, scope.tenant_id, scope.environment):
            return choices
        choices = [{'id': s['localStoreId'], 'name': s['platform'] + ' · ' + s['store_name'],
                    'aliases': [s['localStoreId'], s['store_name']]}
                   for s in profile['stores'] if s['localStoreId'] in scope.store_ids]
    return choices


def resolve_conversation(question, rules, turns, stores):
    """Conservative fallback for provider outages; real mode also asks the model each turn."""
    if 'ACTION_NOT_ALLOWED' in rules.reasons:
        return question, rules
    previous = turns[-1]['response'] if turns else None
    slots = rules.slots.model_copy(deep=True)
    matches = [s['id'] for s in stores if any(mentioned(alias, question) for alias in s['aliases'])]
    if len(matches) == 1:
        slots.store_id = matches[0]
        slots.sources['store_id'] = 'AUTHORIZED_STORE_NAME'
    if not previous:
        return question, rules.model_copy(update={'slots': slots})
    old_slots = AssistantSlots.model_validate(previous.get('slots', {}))
    route = rules.route
    new_topic = bool(re.search(r'新问题|换个问题|另外问|不查|改问|先不', question))
    continuing = (not new_topic and (route == 'UNKNOWN' and not rules.candidates
                  or route == previous['route'] or bool(re.search(r'这款|这个|那款|这笔|那笔|它|继续|还有|那.*呢', question))))
    if continuing and route == 'UNKNOWN' and not rules.candidates:
        route = previous['route']
    listing_routes = {'PRODUCT_LIST', 'INVENTORY'}
    page_reply = bool(re.fullmatch(r'\s*(?:请|再|继续)?\s*(?:下一页|上一页|下页|上页|继续|继续列出|第\s*[1-9]\d{0,4}\s*页)(?:[，, ]*每页\s*\d{1,2}\s*(?:条|个|项|件)?)?[。！!？? ]*', question))
    metric_reply = bool(re.fullmatch(
        r'\s*(?:那|这些商品|这批商品)?(?:的)?(?:库存|可售|在途|冻结|销量)(?:还有|有)?(?:多少|呢)?[。！!？? ]*', question))
    listing_followup = (not new_topic and previous['route'] in listing_routes and old_slots.all_products
                         and rules.route in {'UNKNOWN', 'PRODUCT_LIST', 'INVENTORY'} and not rules.candidates[1:]
                         and (page_reply or metric_reply
                              or previous.get('status') == 'NEEDS_INPUT' and bool(matches)))
    if listing_followup and not slots.sku:
        continuing = True
        route = 'INVENTORY' if rules.route == 'INVENTORY' else previous['route']
        slots.all_products = True
        slots.sources['all_products'] = 'CONVERSATION_CONTEXT'
        slots.page_size = old_slots.page_size
        if 'page' not in slots.sources:
            slots.page = (old_slots.page + 1 if re.search(r'下(?:一)?页|继续', question)
                          else max(1, old_slots.page - 1) if re.search(r'上(?:一)?页', question) else 1)
        if 'page_size' in rules.slots.sources:
            slots.page_size = rules.slots.page_size
        if not slots.date_expression and old_slots.date_from and old_slots.date_to:
            slots.date_from, slots.date_to = old_slots.date_from, old_slots.date_to
            slots.sources['period'] = 'CONVERSATION_CONTEXT'
    if slots.all_products:
        slots.sku = None
        slots.sources.pop('sku', None)
        # A complete-list request discards the preceding product/warehouse restriction.
        if not listing_followup and slots.sources.get('warehouse') == 'CONVERSATION_CONTEXT':
            slots.warehouse = None
            slots.sources.pop('warehouse', None)
    if continuing:
        for name in ('store_id', 'warehouse', 'order_number'):
            if name == 'warehouse' and slots.all_products and not listing_followup:
                continue
            if not getattr(slots, name) and getattr(old_slots, name):
                setattr(slots, name, getattr(old_slots, name))
                slots.sources[name] = 'CONVERSATION_CONTEXT'
        # A new product identifier or a correction must not retain the old SKU.
        correction = bool(re.search(r'换|改|不是|另一|红|蓝|黑|白|绿|黄|灰|码|\b(?:XS|S|M|L|XL|XXL)\b', question, re.I))
        if not slots.all_products and not slots.sku and not correction and old_slots.sku:
            slots.sku = old_slots.sku
            slots.sources['sku'] = 'CONVERSATION_CONTEXT'
    old_question = previous.get('contextQuestion') or turns[-1]['question']
    if slots.all_products:
        effective = question
    elif previous.get('status') == 'NEEDS_INPUT' and continuing:
        effective = (old_question + '\n补充：' + question)[-2000:]
    elif continuing and route == 'DOCUMENT_QA':
        effective = (old_question + '\n本次追问：' + question)[-2000:]
    elif continuing and correction and not rules.slots.sku:
        # Keep the named product while replacing its color/size below in catalog matching.
        effective = (old_question + '\n更正为：' + question)[-2000:]
    else:
        effective = question
    return effective, rules.model_copy(update={'route': route, 'slots': slots,
        'score': max(rules.score, 0.85) if route != 'UNKNOWN' else rules.score,
        'requires_model': rules.requires_model if route == 'UNKNOWN' else False})


def model_context(turns, stores):
    # Business quantities and previous source excerpts never substitute for a fresh query.
    history = []
    remaining = 6500
    for turn in reversed(turns[-8:]):
        response = turn['response']
        item = {'question': turn['question'], 'contextQuestion': response.get('contextQuestion'),
                'route': response['route'], 'slots': response.get('slots', {}),
                'assistantReply': (response.get('answer') or '')[:1000],
                'followup': (response.get('clarification') or {}).get('question'),
                'productCandidates': response.get('facts', {}).get('productCandidates', [])}
        size = len(str(item))
        if size > remaining:
            break
        history.insert(0, item)
        remaining -= size
    return {'previousTurns': history, 'authorizedStores': stores}
