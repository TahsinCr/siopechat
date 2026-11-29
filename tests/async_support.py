"""Drive async application operations from synchronous race and fixture tests."""

import asyncio
import atexit
import inspect
from threading import Lock, Thread

from utils.async_work import invoke

_loop = None
_thread = None
_lock = Lock()


def test_loop():
    global _loop, _thread
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            _thread = Thread(target=_loop.run_forever, name="siopechat-test-loop", daemon=True)
            _thread.start()
    return _loop


@atexit.register
def _shutdown_loop():
    if _loop is None:
        return

    async def drain():
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await _loop.shutdown_asyncgens()
        await _loop.shutdown_default_executor()

    asyncio.run_coroutine_threadsafe(drain(), _loop).result(10)
    _loop.call_soon_threadsafe(_loop.stop)
    _thread.join()
    _loop.close()


def run_sync(call, /, *args, **kwargs):
    try:
        current = asyncio.get_running_loop()
    except RuntimeError:
        current = None
    if current is not None and current is _loop:
        result = call if inspect.isawaitable(call) else call(*args, **kwargs)
        if inspect.isawaitable(result):
            return asyncio.ensure_future(result)
        return result

    async def run():
        if inspect.isawaitable(call):
            return await call
        if inspect.iscoroutinefunction(call):
            return await call(*args, **kwargs)
        result = call(*args, **kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    return asyncio.run_coroutine_threadsafe(run(), test_loop()).result(15)


def inline(work):
    run_sync(work)
    return True


def async_fake(function):
    async def run(*args, **kwargs):
        return await invoke(function, *args, **kwargs)

    return run
