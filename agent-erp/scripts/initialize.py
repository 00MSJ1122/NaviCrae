import json,subprocess,sys,os
from pathlib import Path
root=Path(__file__).resolve().parents[1]
if str(root) not in sys.path:sys.path.insert(0,str(root))
from erp.database import Database
from erp.security import Security
db=Database();Security(db).bootstrap()
result={'tables':len(db.meta.tables),'database':db.engine.url.database,'port':db.engine.url.port}
(root/'var').mkdir(exist_ok=True)
print(json.dumps(result))
