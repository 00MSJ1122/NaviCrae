import ast
from commerce_hub.bootstrap.settings import ROOT


def test_domain_cannot_import_runtime_providers_or_bootstrap():
    forbidden = (
        "commerce_hub.modules.analysis",
        "commerce_hub.modules.intelligence",
        "commerce_hub.modules.integrations",
        "commerce_hub.infrastructure",
        "commerce_hub.bootstrap",
    )
    bad = []
    for file in (ROOT / "src/commerce_hub/modules/domain").rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = (
                [node.module]
                if isinstance(node, ast.ImportFrom)
                else [n.name for n in node.names]
                if isinstance(node, ast.Import)
                else []
            )
            bad.extend(
                (str(file.relative_to(ROOT)), name) for name in names if name and name.startswith(forbidden)
            )
    assert bad == [], bad
