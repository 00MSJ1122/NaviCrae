import json, os, sys
from pathlib import Path
from sqlalchemy import inspect, text
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'commerce-ai-hub'/'src'))
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database
s=Settings(); db=Database(s)
result={'db':{'host':db.engine.url.host,'port':db.engine.url.port,'database':db.engine.url.database},'tables':{}}
with db.engine.connect() as c:
 for t in inspect(c).get_table_names():
  n=c.execute(text('SELECT COUNT(*) FROM `'+t+'`')).scalar()
  result['tables'][t]=n
 result['factSources']=[dict(r._mapping) for r in c.execute(text('SELECT source_system,kind,count(*) n FROM fact_record GROUP BY source_system,kind'))]
 result['snapshotSources']=[{'id':r.id,'sources':[f.get('sourceSystem') for f in r.manifest_json.get('facts',[])],'scenario':r.manifest_json.get('request',{}).get('scenario')} for r in c.execute(text('SELECT id,manifest_json FROM analysis_snapshot')).mappings().all() for r in [type('R',(),dict(r,manifest_json=json.loads(r['manifest_json']) if isinstance(r['manifest_json'],str) else r['manifest_json']))()]]
 result['states']=[dict(r._mapping) for r in c.execute(text('SELECT state,count(*) n FROM analysis_run GROUP BY state'))]
result['settings']={k:getattr(s,k) for k in ['erp_base_url','source_mode','operations_source_mode','replenishment_source_mode','erp_source_profile_id']}
print(json.dumps(result,ensure_ascii=False,default=str))
