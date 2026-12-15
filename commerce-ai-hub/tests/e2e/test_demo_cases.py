import asyncio
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.verify import run_cases
from commerce_hub.bootstrap.settings import ROOT


def test_all_twelve_public_cases_are_replayed_without_real_ai(seeded):
    x = seeded
    c = Container(x.settings, db=x.db, store=x.store)
    report = asyncio.run(run_cases(c, ROOT / "evals/mvp_cases.json", "replay"))
    assert report["gate"] == "LOCAL_REPLAY_PASS"
    assert report["total"] == 12 and report["passed"] == 12
    assert report["realProviderSends"] == 0 and report["readyCases"] == 8
    assert all(not case.get("aiVerified", False) for case in report["cases"])
