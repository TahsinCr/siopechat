"""OpenCode / tui_preview-faithful terminal Markdown, turn, and ephemeral card renderer."""

from __future__ import annotations

from .blocks import (
    format_preview_card_body,
    format_tool_trace_line,
    render_assistant_turn_lines,
    render_ephemeral_card_lines,
    render_turn_pair_lines,
    render_turn_prompt_lines,
    render_user_turn_lines,
)
from .inline import (
    _CODE_TOKEN_RE,
    _FENCE_RE,
    indent_lines,
    render_markdown_rich,
    render_markdown_streaming_rich,
)

__all__ = [
    "_CODE_TOKEN_RE",
    "_FENCE_RE",
    "format_preview_card_body",
    "format_tool_trace_line",
    "indent_lines",
    "render_assistant_turn_lines",
    "render_ephemeral_card_lines",
    "render_markdown_rich",
    "render_markdown_streaming_rich",
    "render_turn_pair_lines",
    "render_turn_prompt_lines",
    "render_user_turn_lines",
]
