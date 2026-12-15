"""Delete specifically audited local teaching-ERP captures; preserve tests and knowledge."""
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]/'commerce-ai-hub/var'
FILES=[
    'runtime/business-forms-erp-probe.json',
    'product_inventory_audit_catalog.json',
    'product_inventory_audit_results.json',
    'product_inventory_audit_variants.json',
    'erp-operations-probe-safe.json',
    'erp-operations-followup-safe.json',
    'runtime/operations-erp-s1.png',
    'runtime/operations-erp-s2.png',
]
deleted=[]
for name in FILES:
    path=(ROOT/name).resolve()
    assert path.is_relative_to(ROOT.resolve())
    if path.is_file():
        size=path.stat().st_size
        path.unlink()
        deleted.append({'path':name,'bytes':size})
result={'deletedLocalCaptures':deleted,'teachingErpTouched':False,
    'preserved':'source contracts, synthetic tests, code reviews, company knowledge',
    'checkedAt':datetime.now(timezone.utc).isoformat()}
target=Path(__file__).resolve().parents[1]/'var/delivery/capture-cleanup.json'
target.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps(result,ensure_ascii=False))
