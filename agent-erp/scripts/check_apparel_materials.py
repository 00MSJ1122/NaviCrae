"""Verify locally generated materials use the platform's actual field extractor."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent/'commerce-ai-hub/src'))
from commerce_hub.modules.collaboration.application.form_extraction import extract_form
from commerce_hub.modules.collaboration.application.form_catalog import validate_values

def main():
    base = ROOT/'var/apparel/apparel-20261116-v1'
    if not base.exists():
        base = ROOT/'var/apparel-preview/apparel-20261116-v1'
    documents = json.loads((base/'documents.json').read_text('utf8'))
    results = []
    for doc in documents:
        text = (base/'documents'/doc['filename']).read_text('utf8')
        values, provenance, extraction = extract_form(doc['businessType'], text)
        issues = extraction['issues'] + validate_values(doc['businessType'], values)
        assert not issues, (doc['filename'], issues)
        results.append({'filename': doc['filename'], 'businessType': doc['businessType'],
            'lineCount': len(values.get('item_list') or []), 'valid': True})
    output = {'documents': len(results), 'valid': len(results), 'kinds': sorted({d['businessType'] for d in documents}),
        'erpBusinessWrites': 0, 'results': results}
    (base/'material-verification.json').write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps({k:v for k,v in output.items() if k != 'results'}, ensure_ascii=False))

if __name__ == '__main__':
    main()
