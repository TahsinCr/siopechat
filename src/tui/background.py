"""Bounded terminal work scheduled on the application event loop."""

import asyncio
import logging

from utils.async_work import invoke


class BackgroundReads:
    def __init__(self, workers: int = 8, capacity: int = 48) -> None:
        self._slots = asyncio.Semaphore(workers)
        self._capacity = capacity
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    def submit(self, operation) -> bool:
        if self._closed or len(self._tasks) >= self._capacity:
            return False

        async def run():
            async with self._slots:
                if not self._closed:
                    await invoke(operation)

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return True

    def _finished(self, task):
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logging.getLogger(__name__).error(
                "Terminal background work failed (%s)", type(error).__name__
            )

    def close(self, *, cancel=False) -> None:
        self._closed = True
        if cancel:
            for task in self._tasks:
                task.cancel()

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
