"""Read-only guard before restarting this task's local Agent services."""
import json
import os
import sys
from pathlib import Path
from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent/'commerce-ai-hub'
sys.path.insert(0, str(HUB/'src'))
os.chdir(HUB)
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database, AnalysisRun, AgentTask

db = Database(Settings())
assert (db.engine.url.host, db.engine.url.port, db.engine.url.database) == ('127.0.0.1', 13308, 'commerce_hub_agents')
with db.uow() as session:
    runs = session.scalar(select(func.count()).select_from(AnalysisRun).where(AnalysisRun.state.in_(['PENDING', 'RUNNING'])))
    tasks = session.scalar(select(func.count()).select_from(AgentTask).where(AgentTask.state == 'RUNNING'))
assert not runs and not tasks, 'ACTIVE_AGENT_WORK_CANNOT_RESTART'
print(json.dumps({'activeRuns': runs, 'activeTasks': tasks, 'safeToRestart': True}))
