"""Async CLI / TUI entry point connecting SiopeBackend to SiopeApp."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
from collections.abc import Sequence

from siopechat_backend import AppPaths, SiopeBackend

from legacy_migrate import migrate_tui_config_once
from tui import __version__
from tui.app import SiopeApp
from tui.audio import warmup_sounddevice


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="siopechat", description="SiopeChat v2 Textual workspace")
    parser.add_argument(
        "--root", default=None, help="Override SiopeChat config/data root directory"
    )
    return parser


async def run_tui(root: str | None = None) -> int:
    """Open SiopeBackend v2 daemon connection cleanly and run the Textual application."""
    paths = AppPaths.resolve(root)
    migrate_tui_config_once(paths.config_dir)
    app_ref: dict[str, SiopeApp] = {}

    def _on_state(state: str) -> None:
        inst = app_ref.get("app")
        if inst is not None:
            inst.on_daemon_state_change(state)

    warmup_task = asyncio.create_task(asyncio.to_thread(warmup_sounddevice))
    try:
        async with SiopeBackend.open(
            root=root,
            client_name="siopechat",
            client_version=__version__,
            retry_timeout_seconds=10.0,
            on_state_change=_on_state,
        ) as backend:
            initial_settings = await backend.settings.get()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(warmup_task), timeout=0.35)
            app = SiopeApp(backend, initial_settings=initial_settings)
            app_ref["app"] = app
            await app.run_async()
    finally:
        if not warmup_task.done():
            warmup_task.cancel()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(warmup_task, timeout=0.5)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Sync wrapper entry point for `siopechat` script and `python -m src`."""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    root = args.root or os.environ.get("SIOPECHAT_HOME")
    return asyncio.run(run_tui(root=root))


if __name__ == "__main__":
    raise SystemExit(main())
