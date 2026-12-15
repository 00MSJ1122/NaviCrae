import json,sys
from pathlib import Path
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'commerce-ai-hub'/'src'))
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.foundation.tls import teaching_host_context
s=Settings()
with httpx.Client(verify=teaching_host_context(s.erp_ca_file,'ERP_TLS_TRUST_NOT_CONFIRMED'),trust_env=False,follow_redirects=False,timeout=20) as c:
 r=c.get('https://47.107.76.124/lingxing-erp/')
 if r.status_code==200: Path('var/teaching-ui-source.html').write_text(r.text,encoding='utf8')
 print(json.dumps({'status':r.status_code,'length':len(r.content),'type':r.headers.get('content-type'),'head':r.text[:1800]},ensure_ascii=True))
 if r.status_code==200: Path('var/teaching-ui-source.html').write_text(r.text,encoding='utf8')
