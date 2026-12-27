"""Clean command handler dispatch table, /help cards, turn actions, and URL confirm."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..registry import split_command_args_with_quotes
from ._shared import CommandHandler, confirm_and_open_url
from .account import ACCOUNT_HANDLERS
from .artifacts import ARTIFACT_HANDLERS
from .chat import CHAT_HANDLERS
from .project import PROJECT_HANDLERS, format_projects_card
from .schedule import SCHEDULE_HANDLERS
from .system import (
    SYSTEM_HANDLERS,
    format_help_detail,
    format_help_overview,
    format_shortcuts_card,
)
from .turn import TURN_HANDLERS, apply_turn_action, trim_pane_messages_for_turn
from .voice import VOICE_HANDLERS

if TYPE_CHECKING:
    from ...app import SiopeApp

HANDLERS: dict[str, CommandHandler] = {
    **SYSTEM_HANDLERS,
    **ACCOUNT_HANDLERS,
    **ARTIFACT_HANDLERS,
    **CHAT_HANDLERS,
    **TURN_HANDLERS,
    **PROJECT_HANDLERS,
    **SCHEDULE_HANDLERS,
    **VOICE_HANDLERS,
}


async def execute_command(app: SiopeApp, raw_line: str) -> None:
    """Parse and run a slash command safely, surfacing any backend error as a toast."""
    try:
        pairs = split_command_args_with_quotes(raw_line.lstrip("/"))
    except ValueError as exc:
        app.notify_toast(f"Command parse error: {exc}")
        return
    if not pairs:
        return
    cmd = pairs[0][0].lower()
    handler = HANDLERS.get(cmd)
    if handler is None:
        app.notify_toast(f"Unknown or incomplete command: /{cmd}")
        return
    prev_quoted = getattr(app, "_current_cmd_tokens_quoted", None)
    app._current_cmd_tokens_quoted = pairs[1:]  # type: ignore[attr-defined]
    try:
        await handler(app, app.workspace.focused, cmd, [v for v, _ in pairs[1:]])
    except Exception as exc:
        app.notify_toast(f"Error: {exc}")
    finally:
        app._current_cmd_tokens_quoted = prev_quoted  # type: ignore[attr-defined]


__all__ = [
    "HANDLERS",
    "CommandHandler",
    "apply_turn_action",
    "confirm_and_open_url",
    "execute_command",
    "format_help_detail",
    "format_help_overview",
    "format_projects_card",
    "format_shortcuts_card",
    "trim_pane_messages_for_turn",
]
