import os
from pathlib import Path
import asyncio
import socket
import threading
import time
import pytest
import uvicorn
from playwright.sync_api import sync_playwright
from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app


@pytest.fixture()
def browser():
    with sync_playwright() as p:
        edge = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
        executable = os.environ.get("PLAYWRIGHT_BROWSER_EXECUTABLE") or (
            edge if Path(edge).exists() else None
        )
        browser = p.chromium.launch(executable_path=executable, headless=True)
        yield browser
        browser.close()


@pytest.fixture()
def web_app(seeded):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    settings = seeded.settings.model_copy(update={"allowed_origin": f"http://127.0.0.1:{port}"})
    c = Container(settings, db=seeded.db, store=seeded.store)
    server = uvicorn.Server(uvicorn.Config(create_app(container=c), log_level="error", access_log=False))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.03)
    assert server.started
    stop = threading.Event()
    worker_errors = []

    def work():
        while not stop.is_set():
            try:
                asyncio.run(c.executor.execute())
            except Exception as e:
                worker_errors.append(type(e).__name__)
            stop.wait(0.05)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    yield c, settings.allowed_origin
    stop.set()
    worker.join(10)
    server.should_exit = True
    thread.join(10)
    sock.close()
    assert not worker_errors, worker_errors
