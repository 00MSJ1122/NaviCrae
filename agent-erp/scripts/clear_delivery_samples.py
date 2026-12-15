"""Remove audited teaching business samples from local delivery reports, preserving schemas and knowledge."""
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HUB = ROOT/'commerce-ai-hub'
DELIVERY = HUB/'docs/delivery'
NOTE = '2026-11-15: teaching-derived business values removed by user-authorized local cleanup; structural evidence retained.'
updated = []


def load(name):
    return json.loads((DELIVERY/name).read_text('utf8'))


def save(name, value):
    value['localBusinessDataCleanup'] = NOTE
    (DELIVERY/name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
    updated.append(name)


def strip_samples(value):
    if isinstance(value, dict):
        for key in list(value):
            if key in {'sample', 'samples', 'variantSamples', 'productSamples', 'statusSamples'}:
                del value[key]
            else:
                strip_samples(value[key])
    elif isinstance(value, list):
        for item in value:
            strip_samples(item)


for name in ['agent-erp-resource-audit-2026-11-14.json', 'product-inventory-source-audit.json']:
    data = load(name)
    strip_samples(data)
    for resource in data.get('liveResources', []):
        if resource.get('query'):
            resource['queryFieldNames'] = list(resource.pop('query'))
    save(name, data)

for name in ['assistant-runtime-20261114.json', 'company-formal-runtime.json']:
    data = load(name)
    for index, case in enumerate(data['cases']):
        if case.get('route') in {'ORDER_STATUS', 'INVENTORY'}:
            data['cases'][index] = {k: v for k, v in case.items() if k in
                {'case', 'http', 'status', 'route', 'verification', 'seconds', 'usage', 'evidenceCount'}}
            data['cases'][index]['businessValuesRemoved'] = True
    save(name, data)

name = 'agent-erp-connection-2026-11-14.json'
data = load(name)
data['replenishment']['failedSkuCount'] = len(data['replenishment'].pop('failedSkus', []))
data['replenishment'].pop('failureReasons', None)
save(name, data)

name = 'agent-erp-runtime-2026-11-14.json'
data = load(name)
data['uncapturedSkuCount'] = len(data.pop('uncapturedSkus', []))
data.get('overview', {}).pop('suggestedAmount', None)
save(name, data)

name = 'erp-submit-runtime-2026-11-14.json'
data = load(name)
data['skuCount'] = len(data.pop('skuIds', []))
save(name, data)

name = 'assistant-pc-runtime.json'
data = load(name)
data.pop('operationsSourceBadge', None)
save(name, data)

removed = []
for relative in ['var/runtime/assistant-pc-1440.png', 'var/runtime/assistant-pc-1280.png',
                 'var/runtime/product-inventory-folded.png', 'var/runtime/product-inventory-detail.png']:
    path = (HUB/relative).resolve()
    assert path.is_relative_to((HUB/'var/runtime').resolve())
    if path.is_file():
        removed.append({'path': relative, 'bytes': path.stat().st_size})
        path.unlink()

report = {'checkedAt': datetime.now(timezone.utc).isoformat(), 'reportsSanitized': updated,
          'deletedBusinessScreenshots': removed, 'teachingErpTouched': False,
          'companyKnowledgeAndSchemasPreserved': True}
target = ROOT/'agent-erp/var/delivery/delivery-sample-cleanup.json'
target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
print(json.dumps(report, ensure_ascii=False))
