"""Async CLI / TUI entry point connecting SiopeBackend to SiopeApp."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence

# On Linux, keep standard ESC+<key> Alt sequences; on macOS keep Kitty protocol for Shift+Enter & Cmd+<key>
if sys.platform.startswith("linux"):
    os.environ.setdefault("TEXTUAL_DISABLE_KITTY_KEY", "1")

from siopechat_backend import SiopeBackend

from tui._win32_keys import install_win32_vt_escape_fix
from tui.app import SiopeApp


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
    install_win32_vt_escape_fix()
    async with SiopeBackend.open(root=root, prepare_accounts=prepare_accounts) as backend:
        app = SiopeApp(backend)
        await app.run_async()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Sync wrapper entry point for `siopechat` script and `python -m src`."""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    root = args.root or os.environ.get("SIOPECHAT_HOME")
    return asyncio.run(run_tui(root=root, prepare_accounts=args.prepare_accounts))


if __name__ == "__main__":
    raise SystemExit(main())
