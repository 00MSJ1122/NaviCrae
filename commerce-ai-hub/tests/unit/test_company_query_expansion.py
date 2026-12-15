import asyncio
from commerce_hub.contracts.assistant import AssistantSlots
from commerce_hub.modules.assistant.documents import DocumentTool
from commerce_hub.modules.intelligence.retrieval.company.types import KnowledgeSearchResult


def test_short_meal_allowance_question_keeps_original_and_adds_company_travel_context():
    # Minimal fake only observes the expensive retrieval boundary; real DocumentTool routes/prepares query.
    class Reader:
        async def search(self,scope,query,types):
            self.query=query
            return KnowledgeSearchResult([],{'mode':'HYBRID','keywordHitCount':0,'vectorHitCount':0})
    reader=Reader()
    result=asyncio.run(DocumentTool(None,reader).query(None,AssistantSlots(),'餐补标准是多少'))
    assert reader.query.startswith('餐补标准是多少')
    assert '差旅' in reader.query and '报销' in reader.query
    assert result.facts['retrieval']['queryExpansion']=='COMPANY_TRAVEL_ALLOWANCE'


def test_employee_personal_allowance_payment_question_is_not_recast_as_policy():
    class Reader:
        async def search(self,scope,query,types):
            self.query=query
            return KnowledgeSearchResult([],{'mode':'HYBRID','keywordHitCount':0,'vectorHitCount':0})
    reader=Reader()
    result=asyncio.run(DocumentTool(None,reader).query(None,AssistantSlots(),'我的餐补到账了吗'))
    assert reader.query=='我的餐补到账了吗'
    assert 'queryExpansion' not in result.facts['retrieval']
