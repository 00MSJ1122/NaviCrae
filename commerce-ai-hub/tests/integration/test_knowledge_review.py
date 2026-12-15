import asyncio
import pytest
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.errors import HubError
from tests.integration.test_api_reports import client_for
from tests.integration.test_knowledge_hybrid import prepared
from tests.integration.test_assistant_documents import components, packet
from commerce_hub.modules.assistant.classifier import classify_rules


@pytest.mark.parametrize('question',[
    'SKU ABC 库存和报销流程一起查',
    '订单号 X 退款状态和公司年假政策分别是什么',
])
def test_policy_does_not_hide_parallel_fact_intent(question):
    result = classify_rules(question)
    assert result.route == 'UNKNOWN' and 'MULTIPLE_INTENTS' in result.reasons


def test_model_tag_change_during_embed_never_searches_old_vectors(seeded):
    _, hybrid, embedding, _, calls = prepared(seeded)
    original = embedding.embed
    async def swap(*args,**kwargs):
        result = await original(*args,**kwargs)
        embedding.digest = 'model-replaced-during-request'
        return result
    embedding.embed = swap
    result = asyncio.run(hybrid.search(seeded.scope,'员工年假',['HANDBOOK']))
    assert result.diagnostics['mode'] == 'BM25_ONLY'
    assert result.diagnostics['degradedReason'] == 'KNOWLEDGE_INDEX_MODEL_CHANGED'
    assert calls == []


def test_draft_cannot_hide_future_formal_version(seeded):
    publisher, reader = components(seeded)
    future = packet(reviewStatus='DRAFT',approvedBy='',version='draft',supersedes=['future-formal'])
    with pytest.raises(HubError,match='DOCUMENT_SUPERSESSION_UNKNOWN'):
        publisher.publish(seeded.scope,future)
    publisher.publish(seeded.scope,packet(version='future-formal'))
    assert reader.search(seeded.scope,'年假',['HANDBOOK'])[0]['version'] == 'future-formal'


def test_legacy_same_packet_can_be_reimported_without_rewriting_provenance(seeded):
    from commerce_hub.foundation.clock import digest
    from commerce_hub.infrastructure.document_models import DocumentVersion
    publisher, _ = components(seeded)
    doc=packet()
    first=publisher.publish(seeded.scope,doc)
    legacy=doc.model_dump(by_alias=True)
    legacy.pop('reviewStatus')
    legacy.pop('sourceFilename')
    with seeded.db.uow() as tx:
        tx.get(DocumentVersion,first['id']).packet_hash=digest(legacy)
    assert publisher.publish(seeded.scope,doc)['id']==first['id']
    assert publisher.publish(seeded.scope,doc.model_copy(update={'source_filename':'旧版原文件.md'}))['id']==first['id']
    with seeded.db.uow() as tx:
        assert tx.get(DocumentVersion,first['id']).source_filename is None


def test_recipe_change_never_reuses_old_active_or_failed_generation(seeded):
    from commerce_hub.infrastructure.knowledge_models import KnowledgeGeneration
    _, hybrid, _, _, _ = prepared(seeded)
    from commerce_hub.modules.intelligence.retrieval.company.indexer import KnowledgeIndexer
    indexer=KnowledgeIndexer(seeded.db,seeded.store,hybrid.settings,hybrid.embedding,hybrid.vectors)
    old=hybrid.reader.active_generation(seeded.scope)
    with seeded.db.uow() as tx:
        tx.get(KnowledgeGeneration,old['id']).chunker_version='company-chunks-0'
    built=asyncio.run(indexer.build(seeded.scope))
    assert built['generation']!=old['id']
    with seeded.db.uow() as tx:
        row=tx.get(KnowledgeGeneration,old['id'])
        row.state='FAILED'
    with pytest.raises(HubError,match='KNOWLEDGE_INDEX_RETRY_CONFLICT'):
        asyncio.run(indexer.build(seeded.scope,retry_generation_id=old['id']))


def test_first_response_revalidates_after_document_tool_returns(seeded):
    reader, hybrid, _, _, _ = prepared(seeded)
    c=Container(seeded.settings,seeded.db,seeded.store)
    c.assistant.documents.hybrid_reader=hybrid
    original=c.assistant.documents.query
    async def revoke_after_query(*args,**kwargs):
        from commerce_hub.infrastructure.document_models import DocumentVersion
        result=await original(*args,**kwargs)
        assert result.evidence
        with seeded.db.uow() as tx:
            tx.get(DocumentVersion,result.evidence[0]['versionId']).revoked=True
        return result
    c.assistant.documents.query=revoke_after_query
    response=client_for(c).post('/assistant/ask',json={'question':'员工年假'},headers={'Idempotency-Key':'revoke-before-first-answer'})
    assert response.status_code == 403, response.text
