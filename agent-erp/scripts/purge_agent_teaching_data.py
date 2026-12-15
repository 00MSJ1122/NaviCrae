"""Explicitly authorized, local-only provenance cleanup; never contacts ERP endpoints."""
import argparse, base64, hashlib, json, os, re, sys
from pathlib import Path
from sqlalchemy import MetaData, select, delete, func, insert
ROOT=Path(__file__).resolve().parents[2]
os.chdir(ROOT/'commerce-ai-hub');sys.path.insert(0,str(ROOT/'commerce-ai-hub/src'))
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.infrastructure.mysql import Database
from commerce_hub.foundation.clock import new_id, utcnow


def serial(value):
 return json.dumps(value,ensure_ascii=False,default=str,sort_keys=True)


def main():
 parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true');args=parser.parse_args()
 settings=Settings();db=Database(settings);url=db.engine.url
 assert (url.host,url.port,url.database)==('127.0.0.1',13308,'commerce_hub_agents'), 'LOCAL_AGENT_DATABASE_ONLY'
 meta=MetaData();meta.reflect(db.engine);root=settings.artifact_root.resolve()
 assert root.is_relative_to((ROOT/'commerce-ai-hub/var').resolve()), 'PRIVATE_AGENT_ARTIFACTS_ONLY'
 with db.engine.begin() as c:
  rows={t.name:[dict(r) for r in c.execute(select(t)).mappings()] for t in meta.sorted_tables}
  assert not any(r['state'] in {'PENDING','RUNNING'} for r in rows['analysis_run']), 'ACTIVE_ANALYSES_MUST_FINISH'
  preserve={k:len(v) for k,v in rows.items() if k in {'actor','auth_session','knowledge_document'} or k.startswith(('company_knowledge','internal_document'))}
  selected={k:set() for k in rows}
  pk=lambda name,r:tuple(r[col.name] for col in meta.tables[name].primary_key.columns)
  marked=set();tainted_files=set();file_json={}
  for p in root.rglob('*'):
   if not p.is_file() or p.stat().st_size>32*1024*1024:continue
   rel=p.relative_to(root).as_posix()
   try:file_json[rel]=json.loads(p.read_text('utf8'))
   except (UnicodeError,ValueError):continue
  def tainted(value):
   text=serial(value)
   return 'TEACHING_ERP' in text or any(token in text for token in marked if token)
  def add(name,row):
   key=pk(name,row)
   if key in selected[name]:return False
   selected[name].add(key)
   for col in ['id','content_hash','source_version','manifest_hash','result_hash','input_hash','output_hash']:
    v=row.get(col)
    if isinstance(v,str) and len(v)>=26:marked.add(v)
   for k,v in row.items():
    if isinstance(v,str) and v.replace('\\','/') in file_json:tainted_files.add(v.replace('\\','/'))
   return True
  for row in rows['fact_record']:
   if row['source_system'].startswith('TEACHING_ERP'):add('fact_record',row)
  for _ in range(20):
   before=sum(map(len,selected.values()))+len(tainted_files)
   for rel,data in file_json.items():
    if rel in tainted_files or tainted(data):
     tainted_files.add(rel);marked.add(rel)
     if len(Path(rel).name)>=26:marked.add(Path(rel).name)
   for name in ['fact_record','analysis_snapshot','analysis_run','agent_task','evidence_item','graph_checkpoint','graph_write',
                'replenishment_proposal','replenishment_execution','business_form','business_form_claim','business_form_event',
                'business_form_execution','assistant_requests','assistant_model_calls','audit_event']:
    for row in rows[name]:
     check=dict(row)
     if name in {'graph_checkpoint','graph_write'}:
      for key,val in row.items():
       if isinstance(val,(bytes,bytearray)):
        check[key]=bytes(val).decode('utf8',errors='replace')
     if tainted(check):add(name,row)
   after=sum(map(len,selected.values()))+len(tainted_files)
   if after==before:break
  else:raise RuntimeError('PROVENANCE_CLOSURE_DID_NOT_CONVERGE')
  # Protect all files reachable from retained rows, including shared knowledge and provider ledgers.
  retained_text='\n'.join(serial(r) for name,records in rows.items() for r in records if pk(name,r) not in selected[name])
  protected=set()
  for _ in range(20):
   found={rel for rel in file_json if rel in retained_text or Path(rel).name in retained_text}
   new=found-protected
   if not new:break
   protected|=new
   retained_text+='\n'+'\n'.join(serial(file_json[rel]) for rel in new)
  removable=tainted_files-protected
  blocked=tainted_files&protected
  report={'database':url.database,'port':url.port,'teachingErpTouched':False,'applied':args.apply,
          'deletedRows':{k:len(v) for k,v in selected.items() if v},'filesToDelete':len(removable),
          'sharedFilesPreserved':len(blocked),'preservedCounts':preserve,'createdAt':utcnow().isoformat()}
  if args.apply:
   for table in reversed(meta.sorted_tables):
    keys=selected[table.name]
    for batch in [list(keys)[i:i+200] for i in range(0,len(keys),200)]:
     for key in batch:
      condition=[column==value for column,value in zip(table.primary_key.columns,key)]
      c.execute(delete(table).where(*condition))
   for name,n in preserve.items():assert c.scalar(select(func.count()).select_from(meta.tables[name]))==n, name+' preservation failed'
   assert c.scalar(select(func.count()).select_from(meta.tables['fact_record']).where(meta.tables['fact_record'].c.source_system.like('TEACHING_ERP%')))==0
   c.execute(insert(meta.tables['audit_event']).values(id=new_id(),actor_id='DEMO_A',analysis_id=None,
       event_type='ERP_SOURCE_REPLACED',reason_code='USER_AUTHORIZED_LOCAL_CLEANUP',details_json=report,created_at=utcnow()))
 if args.apply:
  for rel in removable:
   p=(root/rel).resolve();assert p.is_relative_to(root);p.unlink(missing_ok=True)
  report['remainingTeachingFacts']=0
  delivery=ROOT/'agent-erp/var/delivery';delivery.mkdir(parents=True,exist_ok=True)
  (delivery/'agent-cleanup.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
 print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':main()
