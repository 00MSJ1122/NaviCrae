from typer.testing import CliRunner
from commerce_hub.entrypoints.cli import app
from commerce_hub.entrypoints.doctor import diagnose
from commerce_hub.bootstrap.container import Container


def test_delivery_doctor_and_commands(seeded):
    c = Container(settings=seeded.settings, db=seeded.db, store=seeded.store)
    d = diagnose(c)
    assert d["mysql"] == "READY"
    assert d["milvus"] == d["neo4j"] == "NOT_ENABLED"
    assert d["gate"] == "LOCAL_RUNTIME_READY" and d["realModelGate"] == "BLOCKED"
    cli = CliRunner()
    assert cli.invoke(app, ["worker", "--help"]).exit_code == 0
    assert cli.invoke(app, ["doctor", "--help"]).exit_code == 0


def test_delivery_claims_match_available_evidence(seeded):
    c = Container(settings=seeded.settings, db=seeded.db, store=seeded.store)
    d = diagnose(c)
    assert d["realModelGate"] == "BLOCKED"
    assert d["erpGate"] == "PENDING"
    assert d["formalCxGate"] == "BLOCKED_MISSING_CX_HELDOUT"
