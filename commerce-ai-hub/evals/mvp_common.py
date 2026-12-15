"""Shared bounded task drain; never reset a database or execute unrelated ready tasks."""
from sqlalchemy import select
from commerce_hub.infrastructure.mysql import AgentTask

async def drain(c, aid):
    for _ in range(4):
        with c.db.uow() as s:
            ids = list(s.scalars(select(AgentTask.id).where(AgentTask.analysis_id == aid, AgentTask.state == "READY")))
        if not ids:
            return
        for tid in ids:
            await c.executor.execute(tid)
    raise RuntimeError("MVP_TASK_DRAIN_LIMIT")
