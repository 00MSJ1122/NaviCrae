import asyncio

import pytest

from commerce_hub.entrypoints.workers import analysis


def test_worker_recovers_after_unexpected_failure(monkeypatch, caplog):
    calls = []
    pauses = []

    class Executor:
        async def execute(self):
            calls.append(True)
            if len(calls) == 1:
                raise RuntimeError("private request contents")
            raise asyncio.CancelledError()

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(analysis.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(analysis.serve(Executor()))
    assert len(calls) == 2 and pauses == [1]
    assert "RuntimeError" in caplog.text
    assert "private request contents" not in caplog.text


def test_one_shot_worker_reports_failure():
    class Executor:
        async def execute(self):
            raise RuntimeError("failed")

    with pytest.raises(RuntimeError):
        asyncio.run(analysis.serve(Executor(), once=True))
