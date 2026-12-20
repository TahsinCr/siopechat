"""Cache-backed live `/command` and `@tag` inline completion builders."""

from __future__ import annotations

from .core import (
    ArgCtx,
    CompletionCache,
    active_effort_id,
    eligible_models_for_pane,
    find_model_entry,
    format_model_title,
    resolve_model_effort,
    should_auto_execute_arg_payload,
    sort_models_latest_first,
)
from .tags import build_at_picker, build_slash_picker

__all__ = [
    "ArgCtx",
    "CompletionCache",
    "build_at_picker",
    "build_slash_picker",
    "active_effort_id",
    "eligible_models_for_pane",
    "find_model_entry",
    "format_model_title",
    "resolve_model_effort",
    "should_auto_execute_arg_payload",
    "sort_models_latest_first",
]
