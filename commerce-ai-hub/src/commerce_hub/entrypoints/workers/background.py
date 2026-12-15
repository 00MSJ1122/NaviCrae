"""Keep background ERP work off the HTTP event loop, with managed shutdown."""

import asyncio
import logging
import threading


log = logging.getLogger(__name__)


class BackgroundService:
    def __init__(self, name, serve):
        self.name, self.serve = name, serve
        self.loop = self.task = None
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self):
        self.thread.start()
        return self

    async def _supervise(self):
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        while not self.stopping.is_set():
            try:
                await self.serve()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("%s interrupted (%s); restarting", self.name, type(exc).__name__)
            if not self.stopping.is_set():
                await asyncio.sleep(1)

    def _run(self):
        try:
            asyncio.run(self._supervise())
        except asyncio.CancelledError:
            pass

    async def close(self):
        self.stopping.set()
        if self.loop and self.task and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.task.cancel)
        await asyncio.to_thread(self.thread.join, 15)
        if self.thread.is_alive():
            log.warning("%s is still finishing background work", self.name)
