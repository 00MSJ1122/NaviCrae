from types import SimpleNamespace
from typer.testing import CliRunner
from commerce_hub.entrypoints.cli import app


def test_documented_profile_and_worker_analysis_commands(monkeypatch):
    async def execute():
        return False

    monkeypatch.setattr(
        "commerce_hub.bootstrap.container.Container",
        lambda: SimpleNamespace(executor=SimpleNamespace(execute=execute)),
    )
    monkeypatch.setattr("commerce_hub.entrypoints.doctor.diagnose", lambda c: {"gate": "LOCAL_RUNTIME_READY"})
    runner = CliRunner()
    assert runner.invoke(app, ["doctor", "--profile", "cx_mvp"]).exit_code == 0
    assert runner.invoke(app, ["worker", "analysis", "--profile", "cx_mvp", "--once"]).exit_code == 0
