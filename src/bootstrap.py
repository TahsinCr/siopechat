"""Async CLI / TUI entry point connecting SiopeBackend to SiopeApp."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
from collections.abc import Sequence

from siopechat_backend import SiopeBackend

from tui.app import SiopeApp
from tui.audio import warmup_sounddevice


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="siopechat", description="SiopeChat v2 Textual workspace")
    parser.add_argument(
        "--root", default=None, help="Override SiopeChat config/data root directory"
    )
    parser.add_argument(
        "--prepare-accounts",
        action="store_true",
        help="Eagerly open enabled accounts on startup",
    )
    return parser


async def run_tui(root: str | None = None, *, prepare_accounts: bool = False) -> int:
    """Open SiopeBackend cleanly and run the Textual application."""
    warmup_task = asyncio.create_task(asyncio.to_thread(warmup_sounddevice))
    try:
        async with SiopeBackend.open(root=root, prepare_accounts=prepare_accounts) as backend:
            with contextlib.suppress(Exception):
                await warmup_task
            app = SiopeApp(backend)
            await app.run_async()
    finally:
        if not warmup_task.done():
            warmup_task.cancel()
            with contextlib.suppress(BaseException):
                await warmup_task
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Sync wrapper entry point for `siopechat` script and `python -m src`."""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    root = args.root or os.environ.get("SIOPECHAT_HOME")
    return asyncio.run(run_tui(root=root, prepare_accounts=args.prepare_accounts))


if __name__ == "__main__":
    raise SystemExit(main())
