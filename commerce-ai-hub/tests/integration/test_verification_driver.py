import asyncio
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.paths import ROOT
from commerce_hub.entrypoints.verify import run_cases


def test_public_replay_driver_is_not_quality_acceptance(seeded):
    c = Container(settings=seeded.settings, db=seeded.db, store=seeded.store)
    r = asyncio.run(run_cases(c, ROOT / "evals/mvp_cases.json", "replay"))
    assert r["gate"] == "LOCAL_REPLAY_PASS" and r["passed"] == 12
    assert r["realProviderSends"] == 0
    assert len([x for x in r["cases"] if x["ready"]]) == 8
    assert all(x["candidateDigest"] for x in r["cases"] if x["ready"])
    assert all(x["durationSeconds"] >= 0 for x in r["cases"])
