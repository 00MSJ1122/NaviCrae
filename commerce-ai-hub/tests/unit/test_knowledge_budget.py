import asyncio
import time
from types import SimpleNamespace


def test_slow_sync_acl_does_not_block_event_loop_or_escape_total_budget():
    from commerce_hub.modules.intelligence.retrieval.company.hybrid import HybridDocumentReader
    class SlowReader:
        def visible_chunks(self,*args):
            time.sleep(.15)
            return []
    reader=HybridDocumentReader(SlowReader(),SimpleNamespace(knowledge_embedding_model='bge-m3:latest'),None,None)
    reader.query_timeout = .03
    async def exercise():
        before=time.monotonic()
        task=asyncio.create_task(reader.search(None,'报销流程',[]))
        await asyncio.sleep(.01)
        assert time.monotonic()-before < .06
        result=await task
        assert time.monotonic()-before < .09
        assert not result.hits and result.diagnostics['degradedReason']=='KNOWLEDGE_QUERY_TIMEOUT'
    asyncio.run(exercise())
