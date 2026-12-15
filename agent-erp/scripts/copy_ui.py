import concurrent.futures,json,re,sys
from pathlib import Path
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'commerce-ai-hub'/'src'))
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.foundation.tls import teaching_host_context
s=Settings(); base='https://47.107.76.124/lingxing-erp/'
with httpx.Client(verify=teaching_host_context(s.erp_ca_file,'ERP_TLS_TRUST_NOT_CONFIRMED'),trust_env=False,timeout=30) as c:
 html=Path('var/teaching-ui-source.html').read_text(encoding='utf8')
 paths=sorted(set(re.findall(r'(?:src|href)="(static/[^"?]+)',html)))
 def get(p):
  r=c.get(base+p);r.raise_for_status();Path('web/'+p).write_bytes(r.content);return {'path':p,'bytes':len(r.content)}
 results=list(concurrent.futures.ThreadPoolExecutor(max_workers=4).map(get,paths))
 Path('web/index.html').write_text(html.replace('ERP · 业务工作台','自有 ERP · 业务工作台'),encoding='utf8')
 Path('contracts/ui-origin.json').write_text(json.dumps({'source':base,'files':results,'businessDataCopied':False},indent=2),encoding='utf8')
 print(json.dumps({'staticFiles':len(results),'totalBytes':sum(x['bytes'] for x in results)}))
