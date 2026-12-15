import json, sys, importlib.util, os
from pathlib import Path
import subprocess
from sqlalchemy import MetaData, select, inspect
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'commerce-ai-hub/src'))
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database
os.chdir(Path(__file__).resolve().parents[2]/'commerce-ai-hub')
s=Settings(); db=Database(s)
out={'processes':[], 'relations':{}, 'artifactDirectories':[]}
for pid in json.loads((Path(__file__).resolve().parents[2]/'commerce-ai-hub/var/runtime/local-processes.json').read_text('utf8')).values():
 out['processes'].append({'pid':pid,'status':subprocess.run(['tasklist','/FI','PID eq '+str(pid),'/FO','CSV','/NH'],capture_output=True,text=True,errors='replace').stdout.strip()})
meta=MetaData();meta.reflect(db.engine)
for name,t in meta.tables.items():
 out['relations'][name]={'columns':list(t.c.keys()),'foreignKeys':[{'local':f.parent.name,'target':f.target_fullname} for f in t.foreign_keys]}
out['artifactDirectories']=[p.name for p in s.artifact_root.iterdir()]
with db.engine.connect() as c:
 out['activeRuns']=[r[0] for r in c.execute(select(meta.tables['analysis_run'].c.id).where(meta.tables['analysis_run'].c.state.in_(['PENDING','RUNNING'])))]
 out['assistantRoutes']={}
 for row in c.execute(select(meta.tables['assistant_requests'])).mappings():
  p=s.artifact_root/(row['response_ref'] or '')
  if p.is_file():
   try:
    data=json.loads(p.read_text('utf8'));route=data.get('route');out['assistantRoutes'][route]=out['assistantRoutes'].get(route,0)+1
   except ValueError: pass
print(json.dumps(out,ensure_ascii=False,default=str))
