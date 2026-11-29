"""Shared terminal UI test helpers, kept separate from test case modules."""

import asyncio
from contextlib import contextmanager
from unittest.mock import patch

from prompt_toolkit.application import Application
from prompt_toolkit.data_structures import Point, Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output import DummyOutput

from tests.async_support import run_sync
from tui.chat import ChatView


@contextmanager
def terminal(output=None, **callbacks):
    with (
        create_pipe_input() as pipe,
        patch(
            "tui.chat.view.Application",
            side_effect=lambda **kw: Application(
                input=pipe, output=output if output is not None else DummyOutput(), **kw
            ),
        ),
    ):
        view = ChatView(lambda: [], lambda _: {}, lambda *_: {}, **callbacks)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        operations = view._operations
        original_queue = None
        if loop is None:
            queue = getattr(view.account_service, "queue_active", None)
            if callable(queue):
                original_queue = queue
                view.account_service.queue_active = lambda *a: run_sync(queue, *a)
            for background in (view._reads, view._render_reads, view._operations):
                submit = background.submit
                background.submit = lambda work, submit=submit: run_sync(submit, work)
            start = view._start_send
            view._start_send = lambda **options: run_sync(start, **options)
        try:
            yield view, pipe
        finally:
            if loop is None:
                view._operations = (
                    operations if not hasattr(view._operations, "drain") else view._operations
                )
                try:
                    run_sync(view.close_background_work)
                finally:
                    if original_queue is not None:
                        view.account_service.queue_active = original_queue
            else:
                for background in (view._reads, view._render_reads, view._operations):
                    background.close(cancel=True)


def immediate(read, success, failure, **kwargs):
    try:
        success(run_sync(read))
    except Exception as error:
        failure(str(error))


def click(fragment):
    return fragment[2](
        MouseEvent(Point(0, 0), MouseEventType.MOUSE_UP, MouseButton.LEFT, frozenset())
    )


class ResizableOutput(DummyOutput):
    def __init__(self, *, rows=34, columns=120):
        super().__init__()
        self.rows = rows
        self.columns = columns

    def get_size(self):
        return Size(rows=self.rows, columns=self.columns)


def screen_text(view):
    screen = view.app.renderer._last_screen
    return "\n".join(
        "".join(cell.char for _, cell in sorted(row.items()))
        for _, row in sorted(screen.data_buffer.items())
    )


async def wait_until(predicate, timeout=1):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout)
