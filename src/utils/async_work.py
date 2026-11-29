"""Boundaries for blocking local work and bounded asynchronous fan-out."""

import asyncio
import inspect
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from typing import TypeVar

T = TypeVar("T")


async def blocking(function: Callable[..., T], /, *args, **kwargs) -> T:
    """Wait for an in-progress local transaction or file operation on cancellation."""

    def run():
        try:
            return function(*args, **kwargs)
        except StopIteration as error:
            raise RuntimeError("Blocking operation ended unexpectedly") from error

    task = asyncio.create_task(asyncio.to_thread(run))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError as cancelled:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled() and task.exception() is None:
            result = task.result()
            if inspect.iscoroutine(result):
                result.close()
        raise cancelled


async def invoke(function, /, *args, **kwargs):
    """Invoke a coroutine callback or offload a synchronous callback."""
    if inspect.iscoroutinefunction(function):
        return await function(*args, **kwargs)
    result = await blocking(function, *args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


@asynccontextmanager
async def completed(items: Iterable, operation, *, limit: int) -> AsyncIterator[AsyncIterator]:
    """Keep only the active batch of operations and drain it on early exit."""

    async def run(item):
        try:
            return item, await operation(item)
        except Exception as error:
            return item, error

    source = iter(items)
    tasks: set[asyncio.Task] = set()

    def fill():
        for _ in range(limit - len(tasks)):
            try:
                item = next(source)
            except StopIteration:
                break
            tasks.add(asyncio.create_task(run(item)))

    async def results():
        fill()
        while tasks:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                tasks.remove(task)
                yield task.result()
            fill()

    try:
        yield results()
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
