"""Official packets replace old drafts at the reader/tool boundary, not just UI labels."""
import asyncio
import pytest
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.contracts.assistant import AssistantSlots
from commerce_hub.entrypoints.documents import load_packet
from commerce_hub.modules.assistant.documents import DocumentTool
from tests.integration.test_assistant_documents import components
from commerce_hub.modules.intelligence.retrieval.document_reader import DocumentReader


@pytest.mark.parametrize(('packet_name','question','section'),[
    ('公司制度与员工手册.json','年假天数','03 请假、休假与交接'),
    ('新员工入职流程.json','新员工账号怎么开','05 账户申请与岗位权限'),
    ('跨境电商业务政策与操作规范.json','退款审批政策','09 退货、退款与客户补偿政策'),
    ('制度参数与确认清单.json','P15采购预算审批金额','行政、费用、权限与合同参数'),
])
def test_formal_source_packet_supersedes_draft_in_employee_answers(seeded,packet_name,question,section):
    doc=load_packet(ROOT/'docs/company-knowledge'/packet_name)
    publisher,_=components(seeded)
    old=doc.model_copy(update={'version':'2026.11-draft1','review_status':'DRAFT','approved_by':'','supersedes':[],
        'markdown':doc.markdown+'\n\n## 历史命中对照\n'+question+' OLD-SUPERSEDED-MARKER。'})
    publisher.publish(seeded.scope,old)
    official=publisher.publish(seeded.scope,doc)
    reader=DocumentReader(seeded.db,seeded.store)
    visible=reader.search(seeded.scope,question,[doc.document_type])
    assert visible and all(h['version']=='2026.11-official1' for h in visible)
    assert official['version']=='2026.11-official1'
    response=asyncio.run(DocumentTool(reader).query(seeded.scope,AssistantSlots(),question))
    assert response.status=='ANSWERED'
    assert any(e['section']==section for e in response.evidence)
    assert all(e['reviewStatus']=='APPROVED' and e['version']=='2026.11-official1' for e in response.evidence)
    assert '建议稿' not in response.answer and '尚未正式生效' not in response.answer
    assert 'OLD-SUPERSEDED-MARKER' not in response.answer
    assert not any('建议稿' in s for s in response.limitations)
    assert doc.source_filename in response.answer
    source=reader.evidence(seeded.scope,response.evidence[0]['id'])
    assert source['reviewStatus']=='APPROVED'


def test_official_parameter_register_keeps_unspecified_values_honest(seeded):
    packet=load_packet(ROOT/'docs/company-knowledge/制度参数与确认清单.json')
    publisher,_=components(seeded)
    publisher.publish(seeded.scope,packet.model_copy(update={'supersedes':[]}))
    result=asyncio.run(DocumentTool(DocumentReader(seeded.db,seeded.store)).query(
        seeded.scope,AssistantSlots(),'P15采购预算与审批金额矩阵'))
    assert result.status=='ANSWERED'
    assert all(e['reviewStatus']=='APPROVED' for e in result.evidence)
    assert 'P15' in result.answer and '待公司确认' in result.answer
