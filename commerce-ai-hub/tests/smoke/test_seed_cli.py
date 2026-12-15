from typer.testing import CliRunner
from commerce_hub.entrypoints.cli import app


def test_contract_and_seed_commands_exist(actors):
    runner = CliRunner()
    one = runner.invoke(app, ["contracts", "check", "--profile", "cx_mvp"])
    assert one.exit_code == 0, one.output
    two = runner.invoke(app, ["demo", "seed", "--profile", "cx_mvp"])
    assert two.exit_code == 0, two.output
