"""Find teaching-derived local diagnostic captures outside the live artifact store."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / 'commerce-ai-hub/var'
SKIP = {'private', 'erp-profiles'}
MARKERS = ('TEACHING_ERP', '47.107.76.124', 'MIMI Apparel', '华东服装仓', '华东中转仓')
result = {'root': str(ROOT), 'candidates': [], 'unreadable': [], 'skippedKnowledge': []}
for directory, dirs, files in os.walk(ROOT, onerror=lambda e: result['unreadable'].append(str(e.filename))):
    current = Path(directory)
    dirs[:] = [d for d in dirs if d not in SKIP and 'knowledge' not in d.lower() and '__pycache__' != d]
    for name in files:
        path = current / name
        if path.suffix.lower() not in {'.json', '.jsonl', '.csv', '.txt', '.html', '.md'}:
            continue
        try:
            if path.stat().st_size > 50*1024*1024:
                continue
            raw = path.read_text('utf8')
        except (OSError, UnicodeError):
            continue
        markers = [m for m in MARKERS if m in raw]
        if markers:
            result['candidates'].append({'path': str(path.relative_to(ROOT)), 'bytes': path.stat().st_size,
                'markers': markers, 'json': path.suffix.lower() in {'.json', '.jsonl'}})
target = Path(__file__).resolve().parents[1] / 'var/delivery/agent-file-audit.json'
target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
print(json.dumps(result, ensure_ascii=False))
