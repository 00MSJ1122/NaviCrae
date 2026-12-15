"""Check local Python and browser JavaScript syntax without starting services."""
import json
import py_compile
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = Path('C:/Users/Windows/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe')
python_files = list(ROOT.glob('erp/*.py')) + list(ROOT.glob('scripts/*.py'))
for path in python_files:
    py_compile.compile(str(path), doraise=True)
scripts = list(ROOT.glob('web/static/*.js'))
for path in scripts:
    result = subprocess.run([str(NODE), '--check', str(path)], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(str(path)+': '+result.stderr)
print(json.dumps({'python': len(python_files), 'javascript': len(scripts), 'valid': True}))
