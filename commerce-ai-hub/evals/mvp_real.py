"""After an actual real-model run, apply the separately recorded human rubric."""

import json
import sys
from pathlib import Path
from commerce_hub.entrypoints.quality_gate import assess_real

if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: uv run python evals/mvp_real.py <real-report.json> <human-scores.json>")
    report, scores = [json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:]]
    result = assess_real(report, scores)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["gate"] == "REAL_MODEL_DEMO_PASS" else 1)
