"""Employee assistant orchestration; existing analysis services are reused, not replaced."""
import re
import unicodedata
from dataclasses import replace
from datetime import timedelta
from sqlalchemy import select
from commerce_hub.contracts.assistant import AssistantResponse
from commerce_hub.foundation.clock import iso, parse_time
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.mysql import KnowledgeDocument
from commerce_hub.modules.assistant.classifier import classify_rules
from commerce_hub.modules.assistant.model_classifier import ClassifierModel
from commerce_hub.modules.assistant.repository import AssistantRepository
from decimal import Decimal


class AssistantService:
    def __init__(self, container):
        self.c = container
        self.repository = AssistantRepository(container.db, container.store)
        self.classifier = ClassifierModel(self.repository, container.gateway, container.settings)
        from commerce_hub.modules.assistant.orders import OrderStatusTool
        from commerce_hub.modules.assistant.inventory import InventoryTool

        self.orders = OrderStatusTool(container)
        self.inventory = InventoryTool(container)
        from commerce_hub.modules.assistant.catalog import CatalogTool

        self.catalog = CatalogTool(container)
        from commerce_hub.modules.assistant.documents import DocumentTool
        from commerce_hub.modules.intelligence.retrieval.document_reader import DocumentReader

        self.document_reader = DocumentReader(container.db, container.store)
        hybrid_reader = None
        if container.settings.knowledge_retrieval_mode == 'HYBRID':
            from commerce_hub.modules.intelligence.retrieval.company.embedding import OllamaEmbedding
            from commerce_hub.modules.intelligence.retrieval.company.milvus import MilvusVectors
            from commerce_hub.modules.intelligence.retrieval.company.hybrid import HybridDocumentReader
            hybrid_reader = HybridDocumentReader(self.document_reader, container.settings,
                OllamaEmbedding(container.settings), MilvusVectors(container.settings))
        from commerce_hub.modules.assistant.document_answer import DocumentAnswerer
        answerer = DocumentAnswerer(self.repository, container.gateway, container.settings, self.document_reader)
        self.documents = DocumentTool(self.document_reader, hybrid_reader, answerer)
        self.tools = {'ORDER_STATUS': self._order, 'INVENTORY': self._inventory, 'DOCUMENT_QA': self._documents, 'PRODUCT_LIST': self._catalog}

    async def _documents(self, scope, slots, question, base):
        return await self.documents.query(scope, slots, question, {"id": base.request_id})

    async def _order(self, scope, slots, question, base):
        return await self.orders.query(scope, slots.order_number, slots.store_id)

    async def _inventory(self, scope, slots, question, base):
        return await self.inventory.query(scope, slots, question)

    async def _catalog(self, scope, slots, question, base):
        return await self.catalog.query(scope, slots)

    async def ask(self, scope, session_hash, key, request):
        CurrentAccess(self.c.db).check(scope.to_wire())
        if request.store_id:
            scope.require_store(request.store_id)
        conversational = request.conversation or bool(request.previous_request_id)
        turns = self.repository.conversation(request.previous_request_id, scope, session_hash) if request.previous_request_id else []
        record = self.repository.begin(scope, session_hash, key, request.model_dump(by_alias=True))
        if not record['owner']:
            previous = self.repository.result(record['id'], scope, session_hash)
            if previous:
                response = AssistantResponse.model_validate(previous)
                await self._revalidate(scope, response)
                return response
            recovered = self.repository.recover_incomplete(record['id'], scope, session_hash,
                                                           self.c.settings.provider_mode == 'replay')
            response = AssistantResponse.model_validate(recovered)
            await self._revalidate(scope, response)
            return response
        question, continuation = request.question, False
        if request.continuation_token:
            if not request.clarification_answer:
                raise HubError('CLARIFICATION_ANSWER_REQUIRED', 400)
            parent = self.repository.consume_clarification(
                request.continuation_token, scope, session_hash, request.clarification_answer,
                expected_question=request.question,
            )
            original = self.repository.read_request(parent)
            question += '\n补充说明：' + request.clarification_answer
            continuation = True
        rules = classify_rules(question)
        stores = []
        context = None
        if conversational:
            from commerce_hub.modules.assistant.conversation import store_choices, resolve_conversation, model_context
            stores = store_choices(self.c, scope)
            question, rules = resolve_conversation(question, rules, turns, stores)
            context = model_context(turns, stores)
        if continuation and 'MULTIPLE_INTENTS' in rules.reasons:
            choice = classify_rules(request.clarification_answer)
            if choice.route in rules.candidates:
                rules = rules.model_copy(update={
                    'route': choice.route, 'score': choice.score,
                    'requires_model': False, 'reasons': ['CLARIFIED_INTENT'],
                    'candidates': [choice.route],
                })
        # Explicit scope is checked before classification; conversation may ask for an unresolved store.
        store_id = request.store_id or rules.slots.store_id or (original.get('storeId') if continuation else None)
        if store_id:
            scope.require_store(store_id)
        elif len(scope.store_ids) == 1:
            store_id = scope.store_ids[0]
        elif continuation:
            matches = [sid for sid in scope.store_ids if re.search(r'(?<![A-Za-z0-9_])' + re.escape(sid) + r'(?![A-Za-z0-9_])', request.clarification_answer or '')]
            store_id = matches[0] if len(matches) == 1 else None
        base = AssistantResponse(request_id=record['id'], status='NO_EVIDENCE', route=rules.route, slots=rules.slots,
                                 classification_score=rules.score, usage={'currency': 'CNY', 'knownCost': '0', 'uncertainCost': '0', 'realProviderSends': 0, 'simulation': self.c.settings.provider_mode == 'replay'})
        if 'ACTION_NOT_ALLOWED' in rules.reasons:
            base.answer = '此入口仅查询内部资料和业务事实，不执行退款、发送或工单动作。'
            return self._finish(record, scope, session_hash, base)
        if not conversational and not store_id and rules.route not in {'DOCUMENT_QA', 'PRODUCT_LIST', 'UNKNOWN'}:
            return self._clarify(record, scope, session_hash, base, continuation, '请选择本次查询的店铺。', list(scope.store_ids))
        rules.slots.store_id = store_id
        if store_id:
            rules.slots.sources['store_id'] = 'AUTHORIZED_SELECTION' if request.store_id else 'AUTHORIZED_SCOPE'
        if conversational:
            classification, usage = await self.classifier.classify(record, request.question, rules, context=context)
            question = classification.context_question or question
        else:
            classification, usage = await self.classifier.classify(record, question, rules)
        if classification.slots.store_id and classification.slots.store_id != store_id:
            scope.require_store(classification.slots.store_id)
            if request.store_id:
                raise HubError('CLASSIFIER_STORE_CONFLICT', 409)
            store_id = classification.slots.store_id
        classification.slots.store_id = store_id
        base.route, base.slots, base.source = classification.route, classification.slots, classification.source
        base.classification_score, base.usage = classification.score, usage
        base.context_question = question if conversational else None
        if conversational:
            base.facts['_followupQuestions'] = classification.followup_questions
            base.facts['storeCandidates'] = [{'id': s['id'], 'name': s['name']} for s in stores]
        if classification.route == 'UNKNOWN':
            return self._clarify(record, scope, session_hash, base, continuation,
                                 '请再说说你想了解什么，例如商品名称、订单号，或具体的业务问题。', [], 'intent')
        if not store_id and classification.route not in {'DOCUMENT_QA', 'PRODUCT_LIST'}:
            choices = [s['id'] for s in stores] if conversational else list(scope.store_ids)
            return self._clarify(record, scope, session_hash, base, continuation, '你想查询哪家店铺？直接告诉我店铺名称即可。', choices, 'store')
        if classification.route in {'PRODUCT_FAQ', 'COMPLIANCE_CHECK'}:
            from commerce_hub.modules.assistant.context import resolve_catalog

            _, products = await resolve_catalog(self.c, scope, classification.slots, question)
            if not classification.slots.sku and len(products) > 1:
                base.facts['productCandidates'] = [{k: p.get(k) for k in ('sku', 'productName', 'color', 'size')} for p in products[:10]]
                return self._clarify(record, scope, session_hash, base, continuation,
                    '这款商品有多个规格，你想了解哪个颜色、尺码？', [p['sku'] for p in products[:10]], 'product')
        if classification.route == 'ORDER_STATUS' and not classification.slots.order_number:
            return self._clarify(record, scope, session_hash, base, continuation, '请把订单号发给我，我来查看这笔订单。', [], 'order')
        if classification.route == 'INVENTORY':
            from commerce_hub.modules.assistant.inventory import resolve_period
            from commerce_hub.modules.assistant.context import resolve_catalog

            bundle, products = await resolve_catalog(self.c, scope, classification.slots, question)
            if not classification.slots.all_products and not classification.slots.sku and len(products) > 1:
                base.facts['productCandidates'] = [{k: p.get(k) for k in ('sku', 'productName', 'color', 'size')} for p in products[:10]]
                return self._clarify(record, scope, session_hash, base, continuation,
                    '这款商品有多个规格，你想查询哪个颜色、尺码？', [p['sku'] for p in products[:10]], 'product')
            period = resolve_period(question) or resolve_period(classification.slots.date_expression)
            if not period and classification.slots.date_from and classification.slots.date_to:
                period = (classification.slots.date_from, classification.slots.date_to)
            if not period and not classification.slots.date_expression and bundle:
                period = (bundle['salesWindow']['fromDate'], bundle['salesWindow']['toDate'])
                classification.slots.sources['period'] = 'LATEST_CAPTURED_SALES_WINDOW'
            if period:
                classification.slots.date_from, classification.slots.date_to = period
                classification.slots.sources.setdefault('period', 'HOST_PARSED_ASIA_SHANGHAI')
            if not (classification.slots.sku or classification.slots.all_products) or not period:
                missing = 'product' if not (classification.slots.sku or classification.slots.all_products) else 'period'
                prompt = '你想查询哪款商品？告诉我商品名称或货号就可以，知道颜色和尺码也可以一起发来。' if missing == 'product' else '你想查看哪段时间的数据？'
                return self._clarify(record, scope, session_hash, base, continuation, prompt, [], missing)
        tool = self.tools.get(classification.route)
        if tool:
            try:
                response = await tool(scope, classification.slots, question, base)
            except HubError as exc:
                if exc.status == 403:
                    raise
                base.status, base.limitations = 'NO_EVIDENCE', [exc.code]
                base.answer = '当前来源缺少匹配记录或采集条件；未将未知数据视为零。'
                return self._finish(record, scope, session_hash, base)
            response.request_id = record['id']
            response.context_question = base.context_question
            response.slots, response.source, response.classification_score = classification.slots, classification.source, classification.score
            response.usage = merge_usage(usage, response.usage)
            await self._revalidate(scope, response)
            return self._finish(record, scope, session_hash, response)
        if classification.route in {'ORDER_STATUS', 'INVENTORY', 'DOCUMENT_QA'}:
            base.status = 'CAPABILITY_NOT_CONNECTED'
            base.answer = '已识别问题类型；该只读查询适配器尚在接入，当前未生成业务答案。'
            return self._finish(record, scope, session_hash, base)
        scenario_request = self._policy_request(scope, classification, question)
        if not scenario_request:
            from commerce_hub.modules.assistant.context import erp_policy_request

            scenario_request = erp_policy_request(self.c, scope, classification, question)
        if not scenario_request and 'erp-readonly' in {self.c.settings.source_mode, self.c.settings.operations_source_mode} and classification.route in {'PRODUCT_FAQ', 'COMPLIANCE_CHECK', 'RETURN_GUIDANCE'}:
            if classification.route == 'RETURN_GUIDANCE' and classification.slots.order_number:
                return self._clarify(record, scope, session_hash, base, continuation,
                    '这笔订单尚无可用的退货评估资料，请补充已采集的订单号。', [])
            # Company product / compliance guidance is read from approved internal material.
            response = await self.documents.query(scope, classification.slots, question, record)
            response.request_id, response.route = record['id'], classification.route
            response.context_question = base.context_question
            response.source, response.classification_score = classification.source, classification.score
            response.usage = merge_usage(usage, response.usage)
            response.facts['internalDocuments'] = True
            await self._revalidate(scope, response)
            return self._finish(record, scope, session_hash, response)
        if not scenario_request:
            return self._clarify(record, scope, session_hash, base, continuation,
                                 '请告诉我适用的市场或平台、国家和商品类别；如果是具体退货订单，也请提供订单号。', [], 'policy')
        try:
            selected_scope = replace(scope, store_ids=(store_id,))
            created = self.c.analyses.create(selected_scope, scenario_request, 'assistant:' + record['id'])
            base.analysis_id = created['analysisId']
            base.status, base.verification = 'PENDING', 'PENDING'
        except HubError as exc:
            if exc.code == 'ANALYSIS_ALREADY_EXISTS':
                base.analysis_id = exc.details['existingAnalysisId']
                base.status, base.verification = 'PENDING', 'PENDING'
            elif exc.status == 403:
                raise
            else:
                base.status = 'NO_EVIDENCE'
                base.limitations = [exc.code]
                base.answer = '当前资料或模型条件尚未满足，请补充必要业务信息后重试。'
        return self._finish(record, scope, session_hash, base)

    async def _revalidate(self, scope, response):
        if response.slots.store_id:
            scope.require_store(response.slots.store_id)
        if response.analysis_id:
            with self.c.db.uow() as s:
                self.c.analyses.authorize(s, scope, response.analysis_id)
            await self.c.origin.check(scope, response.analysis_id)
        if response.route == 'DOCUMENT_QA' or response.facts.get('internalDocuments'):
            for ref in response.evidence:
                fresh = (self.document_reader.chunk_evidence(scope, ref['chunkId']) if ref.get('chunkId')
                         else self.document_reader.evidence(scope, ref['id']))
                if (fresh['contentHash'] != ref['contentHash']
                        or fresh.get('chunkHash') != ref.get('chunkHash')
                        or fresh.get('sourceFilename') != ref.get('sourceFilename')):
                    raise HubError('SOURCE_CHANGED', 409)
        elif response.route == 'ORDER_STATUS':
            for ref in response.evidence:
                await self.orders.evidence(scope, ref['id'])
        elif response.route == 'PRODUCT_LIST' and response.evidence:
            current = await self.catalog.query(scope, response.slots)
            if current.evidence != response.evidence or current.facts != response.facts:
                raise HubError('SOURCE_CHANGED', 409)
        elif response.route == 'INVENTORY' and response.evidence:
            # Reusing cached quantities still requires current origin and snapshot checks.
            current = await self.inventory.query(scope, response.slots)
            if ([e['contentHash'] for e in current.evidence] != [e['contentHash'] for e in response.evidence]
                    or current.facts.get('rows') != response.facts.get('rows')):
                raise HubError('SOURCE_CHANGED', 409)
        CurrentAccess(self.c.db).check(scope.to_wire())

    def _finish(self, record, scope, session_hash, response):
        response.facts.pop('_followupQuestions', None)
        self.repository.finish(record['id'], scope, session_hash, response.model_dump(by_alias=True))
        return response

    def _clarify(self, record, scope, session_hash, response, continuation, question, options, field='policy'):
        if continuation and not response.context_question:
            response.status, response.clarification = 'NO_EVIDENCE', None
            response.answer = '补充后仍缺少明确查询条件，请将商品、订单或适用市场信息补充到问题中后重新查询。'
            response.limitations = [question]
        else:
            token = self.repository.issue_clarification(record['id'], scope, session_hash)
            question = response.facts.get('_followupQuestions', {}).get(field) or question
            response.status = 'NEEDS_INPUT'
            response.clarification = {'question': question, 'options': options, 'continuationToken': token}
        return self._finish(record, scope, session_hash, response)

    def _policy_request(self, scope, classification, question):
        intent = {'PRODUCT_FAQ': 'KNOWLEDGE_QA', 'RETURN_GUIDANCE': 'RETURN_GUIDANCE', 'COMPLIANCE_CHECK': 'COMPLIANCE_CHECK'}[classification.route]
        family = {'KNOWLEDGE_QA': 'PRODUCT_FAQ', 'RETURN_GUIDANCE': 'RETURN_STANDARD', 'COMPLIANCE_CHECK': 'COMPLIANCE_CHECKLIST'}[intent]
        normalized = unicodedata.normalize('NFKC', question).lower()
        def explicitly_mentions(value):
            return isinstance(value, str) and bool(re.search(r'(?<![a-z0-9_])' + re.escape(value.lower()) + r'(?![a-z0-9_])', normalized))
        with self.c.db.uow() as s:
            CurrentAccess(self.c.db).check(scope.to_wire(), s)
            docs = list(s.scalars(select(KnowledgeDocument).where(KnowledgeDocument.tenant_id == scope.tenant_id,
                        KnowledgeDocument.environment == scope.environment, KnowledgeDocument.policy_family == family,
                        KnowledgeDocument.revoked.is_(False))))
            matches = []
            for doc in docs:
                if classification.slots.store_id not in doc.store_ids:
                    continue
                meta = doc.metadata_json
                for category in meta.get('productCategories', []):
                    if all(explicitly_mentions(v) for v in (meta.get('marketplace'), meta.get('jurisdictionCountry'), category)):
                        matches.append((meta.get('marketplace'), meta.get('jurisdictionCountry'), category))
        matches = list(dict.fromkeys(matches))
        if len(matches) != 1:
            return None
        marketplace, country, category = matches[0]
        # Explicit fixture mode retains its announced business date, never applied to ERP.
        if self.c.settings.source_mode != 'fixture':
            return None
        end = parse_time(self.c.settings.demo_business_asof)
        purpose = 'CHECKLIST_REVIEW' if intent == 'COMPLIANCE_CHECK' else 'ORDER_ASSESSMENT' if classification.slots.order_number and intent == 'RETURN_GUIDANCE' else 'GENERAL_GUIDANCE'
        return {'scenario': 'CX_KNOWLEDGE', 'window': {'from': iso(end - timedelta(days=30)), 'to': iso(end)},
                'asOf': iso(end), 'currency': 'USD', 'businessTimezone': 'UTC', 'skuIds': [],
                'parameters': {'intent': intent, 'purpose': purpose, 'question': question, 'marketplace': marketplace,
                               'jurisdictionCountry': country, 'jurisdictionRegion': None, 'productCategory': category,
                               'subjectOrderId': classification.slots.order_number if purpose == 'ORDER_ASSESSMENT' else None,
                               'language': 'zh-CN', 'audience': 'INTERNAL_ONLY'}}


def merge_usage(classification, tool):
    if not tool.get('documentAnswer'):
        return classification
    return {**classification, **tool,
        'realProviderSends': classification.get('realProviderSends', 0) + tool.get('realProviderSends', 0),
        **{name: format(Decimal(classification.get(name, '0')) + Decimal(tool.get(name, '0')), 'f')
           for name in ('knownCost', 'uncertainCost')}}
