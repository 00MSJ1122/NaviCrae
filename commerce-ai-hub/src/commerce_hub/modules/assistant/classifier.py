"""Versioned lexical routing. Scores are heuristics, not probabilities."""

import re
import unicodedata
from commerce_hub.contracts.assistant import AssistantSlots, Classification, Route

RULE_VERSION = "employee-rules-4"
HIGH_SCORE = 0.8
MIN_MARGIN = 0.2

KEYWORDS: dict[Route, tuple[str, ...]] = {
    "ORDER_STATUS": ("订单状态", "物流", "到哪", "发货了吗", "发货状态", "付款状态", "支付状态", "退款状态", "order status", "tracking", "签收了吗"),
    "INVENTORY": ("库存", "还有多少", "有货", "缺货", "可用量", "在途", "inventory", "stock", "销量", "卖了多少", "售出多少"),
    "DOCUMENT_QA": ("员工手册", "年假", "请假", "考勤", "报销", "差旅", "入职", "离职", "绩效", "薪酬", "流程", "审批", "制度", "sop", "handbook"),
    "PRODUCT_FAQ": ("保养", "清洁", "使用方法", "产品说明", "商品说明", "尺码建议", "材质", "怎么洗", "product care", "clean"),
    "RETURN_GUIDANCE": ("退货", "能退", "退款政策", "退换", "售后", "return policy", "return guidance"),
    "COMPLIANCE_CHECK": ("合规", "认证要求", "核查清单", "compliance"),
}
ACTION = re.compile(
    r"(?:帮我|请|直接|立即).{0,6}(?:退款|批准退货|创建工单|发消息)|"
    r"发送给客户|创建工单|issue\s+a\s+refund|approve\s+this\s+return",
    re.I,
)
IDENTIFIER = r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}"


def extract_slots(text: str) -> AssistantSlots:
    slots = AssistantSlots()
    patterns = {
        "order_number": rf"(?:订单号?|order(?:\s*(?:number|no\.?))?)\s*[:#：]?\s*({IDENTIFIER})",
        "sku": rf"(?:\bsku\b|货号)\s*[:#：]?\s*({IDENTIFIER})",
        "warehouse": r"\b([A-Za-z0-9_-]{1,64})\s*仓(?:库)?",
        "store_id": rf"(?:店铺|store)\s*[:#：]?\s*({IDENTIFIER})",
    }
    for name, pattern in patterns.items():
        matches = list(dict.fromkeys(re.findall(pattern, text, re.I)))
        if len(matches) == 1:
            setattr(slots, name, matches[0])
            slots.sources[name] = "EXPLICIT_LABEL"
    # Only the well-defined demo identifier grammar is accepted without a label.
    if not slots.order_number:
        matches = list(dict.fromkeys(re.findall(r"\bSYN-ORDER-[A-Za-z0-9-]+\b", text, re.I)))
        if len(matches) == 1:
            slots.order_number = matches[0]
            slots.sources["order_number"] = "KNOWN_IDENTIFIER_GRAMMAR"
    date = re.search(r"最近\d{1,3}天|上个月|本个月|这个月|上月|本月|上周|本周|昨天|今天|\d{4}-\d{2}-\d{2}", text)
    if date:
        slots.date_expression = date.group()
        slots.sources["date_expression"] = "EXPLICIT_EXPRESSION"
    all_products = re.search(
        r'(?:所有|全部|全店|全量)(?:的)?(?:商品|产品|货品|sku)|'
        r'(?:商品|产品|货品)(?:目录|列表|清单)|'
        r'(?:有哪些|有什么)(?:商品|产品)|(?:商品|产品).{0,3}(?:有哪些|有什么)|'
        r'(?:商品|产品).{0,3}都.{0,4}(?:列|查|看|展示)|'
        r'(?:list|show|query)\s+all\s+(?:products|items|skus)', text, re.I,
    )
    if all_products:
        slots.all_products = True
        slots.sources['all_products'] = 'EXPLICIT_ALL_PRODUCTS'
    page = re.search(r'第\s*([1-9]\d{0,4})\s*页', text)
    if page:
        slots.page = int(page.group(1))
        slots.sources['page'] = 'EXPLICIT_PAGE'
    size = re.search(r'每页\s*(50|[1-4]\d|[1-9])\s*(?:条|个|项|件)?(?!\d)', text)
    if size:
        slots.page_size = int(size.group(1))
        slots.sources['page_size'] = 'EXPLICIT_PAGE_SIZE'
    return slots


def classify_rules(question: str) -> Classification:
    text = unicodedata.normalize("NFKC", question).strip()
    slots = extract_slots(text)
    if ACTION.search(text):
        return Classification(slots=slots, reasons=["ACTION_NOT_ALLOWED"], requires_model=False)
    lower = text.lower()
    policy_question = any(key in lower for key in (
        '流程', '制度', '规范', '审批', '发货承诺', '规定', '出差', '政策依据',
        '退货政策', '退款政策', '员工手册', '入职', '离职', '报销', '年假', '考勤',
    ))
    # Explicit legacy fixture policy requests retain their original analysis bridge.
    legacy_fixture = 'synthetic_market' in lower and 'syn_' in lower
    business_guidance = bool(re.search(r'(?:破损|损坏|运输异常).*(?:处理|怎么办)|上架.*(?:准备|材料)|(?:商品|产品).*建档', lower))
    explicit_fact = (
        bool(slots.sku) and any(key in lower for key in KEYWORDS['INVENTORY'])
        or bool(slots.order_number) and any(key in lower for key in KEYWORDS['ORDER_STATUS'])
    )
    employee_guidance = (not explicit_fact
        and bool(re.search(r'(?:新员工|员工|岗位).*(?:账号|账户|培训|带教|检查|培养)', lower)))
    added_policy = any(key in lower for key in (
        '试用期', '转正', '餐补', '住宿标准', '退款权限', '补偿上限', '发货时限',
    ))
    if explicit_fact:
        added_policy = bool(re.search(
            r'(?:试用期|转正|餐补|住宿|退款权限|补偿|发货时限).{0,8}'
            r'(?:标准|条件|多久|多长|几天|多少|需要|要求|规则|材料)', lower))
    policy_question = policy_question or business_guidance or employee_guidance or added_policy
    parallel_fact = (policy_question and re.search(r'和|以及|并且|同时|分别|一起', lower)
                     and any(key in lower for key in ('库存', '物流', '订单状态', '退款状态', '发货了吗', '付款状态', '支付状态', '还有多少')))
    if parallel_fact:
        fact_route: Route = 'INVENTORY' if '库存' in lower or '还有多少' in lower else 'ORDER_STATUS'
        return Classification(slots=slots, candidates=[fact_route, 'DOCUMENT_QA'],
                              reasons=['MULTIPLE_INTENTS', RULE_VERSION], requires_model=False)
    factual_question = any(key in lower for key in ('发货了吗', '订单状态', '退款状态', '付款状态', '支付状态', '到哪了', '库存多少', '还有多少'))
    if policy_question and not legacy_fixture and not factual_question:
        return Classification(route='DOCUMENT_QA', slots=slots, score=0.95, candidates=['DOCUMENT_QA'],
                              reasons=[RULE_VERSION, 'COMPANY_POLICY_QUESTION'], requires_model=False)
    hits = [(route, [key for key in keys if key in lower]) for route, keys in KEYWORDS.items()]
    hits = [(route, keys) for route, keys in hits if keys]
    if len(hits) > 1:
        return Classification(
            slots=slots, candidates=[r for r, _ in hits],
            reasons=["MULTIPLE_INTENTS", RULE_VERSION], requires_model=False,
        )
    if not hits and slots.all_products:
        return Classification(route='PRODUCT_LIST', slots=slots, score=0.95, candidates=['PRODUCT_LIST'],
                              reasons=[RULE_VERSION, 'PRODUCT_LIST_QUERY'], requires_model=False)
    if hits:
        route, keys = hits[0]
        return Classification(
            route=route, slots=slots, score=0.9, candidates=[route],
            reasons=[RULE_VERSION, *("KEYWORD:" + k for k in keys)], requires_model=False,
        )
    return Classification(slots=slots, reasons=["NO_DECISIVE_RULE", RULE_VERSION])
