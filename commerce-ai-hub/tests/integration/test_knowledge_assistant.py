import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.modules.assistant.classifier import classify_rules
from commerce_hub.infrastructure.mysql import Actor
from tests.integration.test_api_reports import client_for
from tests.integration.test_knowledge_hybrid import prepared


@pytest.mark.parametrize(('question','route'), [
    ('刚入职第一天做什么','DOCUMENT_QA'), ('出差回来钱怎么报','DOCUMENT_QA'),
    ('公司发货承诺怎么规定','DOCUMENT_QA'), ('订单号 X 的退货政策依据是什么','DOCUMENT_QA'),
    ('退款审批政策是什么','DOCUMENT_QA'), ('客户退款审批流程','DOCUMENT_QA'),
    ('产品合规检查流程','DOCUMENT_QA'), ('公司 SKU 库存差异处理规范','DOCUMENT_QA'),
    ('订单号 X 发货了吗','ORDER_STATUS'), ('订单号 X 退款状态如何','ORDER_STATUS'),
    ('客户说商品破损该怎么处理','DOCUMENT_QA'), ('上架欧洲站要准备什么','DOCUMENT_QA'),
    ('SYNTHETIC_MARKET US SYN_DEVICE 退款政策','RETURN_GUIDANCE'),
])
def test_policy_vs_fact_route(question, route):
    assert classify_rules(question).route == route


def test_multi_store_company_query_needs_no_store_and_shows_file(seeded):
    _, hybrid, _, _, _ = prepared(seeded)
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).store_ids = ['SA','SX']
    c = Container(seeded.settings, seeded.db, seeded.store)
    c.assistant.documents.hybrid_reader = hybrid
    client = client_for(c)
    response = client.post('/assistant/ask',json={'question':'员工手册年假'},headers={'Idempotency-Key':'company-no-store'})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['status'] == 'ANSWERED' and body['route'] == 'DOCUMENT_QA'
    assert '员工年假' in body['answer']
    assert '员工制度.md' not in body['answer']
    assert body['verification'] == 'MODEL_GROUNDED'
    assert body['facts']['retrieval']['mode'] == 'HYBRID'
    assert body['evidence'][0]['chunkId'] and body['evidence'][0]['sourceFilename'] == '员工制度.md'
    assert body['usage']['realProviderSends'] == 0
    ref = client.get(body['evidence'][0]['url'])
    assert ref.status_code == 200 and ref.json()['sourceFilename'] == '员工制度.md'


def test_explicit_cross_store_company_question_checks_before_embedding(seeded):
    _, hybrid, embedding, _, _ = prepared(seeded)
    async def unexpected(*args,**kwargs):
        pytest.fail('embedding called before explicit store access check')
    embedding.fingerprint = unexpected
    c = Container(seeded.settings, seeded.db, seeded.store)
    c.assistant.documents.hybrid_reader = hybrid
    response = client_for(c).post('/assistant/ask',json={'question':'员工年假','storeId':'OTHER'},headers={'Idempotency-Key':'denied-company'})
    assert response.status_code == 403


def test_cached_chunk_response_rechecks_chunk_integrity(seeded):
    from commerce_hub.infrastructure.knowledge_models import KnowledgeChunk
    _, hybrid, _, _, _ = prepared(seeded)
    c = Container(seeded.settings, seeded.db, seeded.store)
    c.assistant.documents.hybrid_reader = hybrid
    client = client_for(c)
    args = dict(json={'question':'员工年假'},headers={'Idempotency-Key':'cached-company'})
    first = client.post('/assistant/ask',**args)
    assert first.status_code == 200 and first.json()['status'] == 'ANSWERED'
    chunk_id = first.json()['evidence'][0]['chunkId']
    with seeded.db.uow() as s:
        s.get(KnowledgeChunk,chunk_id).content_hash = '0'*64
    assert client.post('/assistant/ask',**args).status_code == 409
