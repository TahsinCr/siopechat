"""Parent/child English slash-command registry with capability & argument metadata."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

TOOL_CAPABILITY_BY_NAME: dict[str, str] = {
    "web": "web_search",
    "research": "deep_research",
    "image": "image_generation",
}


@dataclass(frozen=True, slots=True)
class CommandDef:
    """Metadata describing an English slash action."""

    name: str
    parent: str | None = None
    children: tuple[str, ...] = ()
    fixed_args: tuple[str, ...] = ()
    required_capability: str | None = None
    needs_turn_selection: bool = False
    is_picker: bool = False
    requires_args: bool = False
    min_args: int = 0
    hidden_from_help: bool = False


COMMANDS: tuple[CommandDef, ...] = (
    CommandDef("help", children=()),
    CommandDef("news"),
    CommandDef("version"),
    CommandDef(
        "account",
        children=(
            "account-list",
            "account-add",
            "account-update",
            "account-disable",
            "account-enable",
            "account-delete",
            "account-verify",
            "account-status",
            "auth",
        ),
        is_picker=True,
    ),
    CommandDef("account-list", parent="account"),
    CommandDef("account-add", parent="account", requires_args=True, min_args=3),
    CommandDef("account-update", parent="account", requires_args=True, min_args=2),
    CommandDef("account-disable", parent="account", requires_args=True, min_args=1),
    CommandDef("account-enable", parent="account", requires_args=True, min_args=1),
    CommandDef("account-delete", parent="account", requires_args=True, min_args=1),
    CommandDef("account-verify", parent="account", requires_args=True, min_args=1),
    CommandDef("account-status", parent="account"),
    CommandDef(
        "auth", parent="account", fixed_args=("login", "chatgpt", "gemini", "claude", "grok")
    ),
    CommandDef("model", required_capability="models", is_picker=True),
    CommandDef("effort", required_capability="effort", is_picker=True),
    CommandDef("tool", fixed_args=("none", "web", "research", "image")),
    CommandDef(
        "research",
        required_capability="deep_research",
        fixed_args=("start", "pause", "cancel", "wait"),
        requires_args=True,
        min_args=1,
    ),
    CommandDef(
        "chat",
        children=(
            "chat-list",
            "chat-open",
            "chat-new",
            "chat-temp",
            "chat-close",
            "chat-top",
            "chat-bottom",
            "chat-prev",
            "chat-next",
            "chat-older",
            "chat-rename",
            "chat-delete",
            "chat-move",
            "chat-copy",
            "chat-download",
        ),
    ),
    CommandDef("chat-list", parent="chat"),
    CommandDef("chat-open", parent="chat", requires_args=True, min_args=1),
    CommandDef("chat-new", parent="chat"),
    CommandDef("chat-temp", parent="chat", required_capability="temporary"),
    CommandDef("chat-close", parent="chat"),
    CommandDef("chat-top", parent="chat"),
    CommandDef("chat-bottom", parent="chat"),
    CommandDef("chat-prev", parent="chat"),
    CommandDef("chat-next", parent="chat"),
    CommandDef("chat-older", parent="chat"),
    CommandDef(
        "chat-rename",
        parent="chat",
        required_capability="rename",
        requires_args=True,
        min_args=1,
    ),
    CommandDef("chat-delete", parent="chat", required_capability="delete"),
    CommandDef(
        "chat-move",
        parent="chat",
        required_capability="project_membership",
        requires_args=True,
        min_args=1,
    ),
    CommandDef("chat-copy", parent="chat"),
    CommandDef("chat-download", parent="chat", fixed_args=("json", "markdown")),
    CommandDef(
        "project",
        children=(
            "project-list",
            "project-info",
            "project-details",
            "project-chat-list",
            "project-chat-open",
            "project-chat-new",
            "project-create",
            "project-rename",
            "project-delete",
            "project-instructions",
            "project-files",
            "project-attach",
            "project-detach",
        ),
        required_capability="projects",
    ),
    CommandDef("project-list", parent="project", required_capability="projects"),
    CommandDef(
        "project-info",
        parent="project",
        required_capability="projects",
        requires_args=True,
        min_args=1,
    ),
    CommandDef("project-details", parent="project", required_capability="projects"),
    CommandDef(
        "project-chat-list",
        parent="project",
        required_capability="projects",
        requires_args=True,
        min_args=1,
    ),
    CommandDef(
        "project-chat-open",
        parent="project",
        required_capability="projects",
        requires_args=True,
        min_args=2,
    ),
    CommandDef(
        "project-chat-new",
        parent="project",
        required_capability="projects",
        requires_args=True,
        min_args=1,
    ),
    CommandDef(
        "project-create",
        parent="project",
        required_capability="project_create",
        requires_args=True,
        min_args=1,
    ),
    CommandDef(
        "project-rename",
        parent="project",
        required_capability="project_update",
        requires_args=True,
        min_args=2,
    ),
    CommandDef(
        "project-delete",
        parent="project",
        required_capability="project_delete",
        requires_args=True,
        min_args=1,
    ),
    CommandDef(
        "project-instructions",
        parent="project",
        required_capability="project_update",
        requires_args=True,
        min_args=2,
    ),
    CommandDef(
        "project-files",
        parent="project",
        required_capability="resources",
        requires_args=True,
        min_args=1,
    ),
    CommandDef(
        "project-attach",
        parent="project",
        required_capability="resources",
        requires_args=True,
        min_args=2,
    ),
    CommandDef(
        "project-detach",
        parent="project",
        required_capability="resources",
        requires_args=True,
        min_args=2,
    ),
    CommandDef(
        "attach",
        children=("attach-remove", "attach-clear", "attach-download"),
        requires_args=True,
        min_args=1,
    ),
    CommandDef("attach-remove", parent="attach", requires_args=True, min_args=1),
    CommandDef("attach-clear", parent="attach"),
    CommandDef("attach-download", parent="attach", requires_args=True, min_args=1),
    CommandDef(
        "artifact",
        children=("artifact-open", "artifact-close", "artifact-download"),
    ),
    CommandDef("artifact-open", parent="artifact", requires_args=True, min_args=1),
    CommandDef("artifact-close", parent="artifact"),
    CommandDef("artifact-download", parent="artifact", requires_args=True, min_args=1),
    CommandDef("download-list", children=("download-remove",)),
    CommandDef("download-remove", parent="download-list", requires_args=True, min_args=1),
    CommandDef("copy", fixed_args=("response", "prompt", "think"), needs_turn_selection=True),
    CommandDef("select"),
    CommandDef("edit", required_capability="message_edit", needs_turn_selection=True),
    CommandDef("retry", required_capability="message_retry", needs_turn_selection=True),
    CommandDef("branch", required_capability="chat_branch", needs_turn_selection=True),
    CommandDef("branch-split", required_capability="chat_branch", needs_turn_selection=True),
    CommandDef("collapse-prompts"),
    CommandDef(
        "search",
        fixed_args=("all", "chats", "messages", "projects", "artifacts", "sources"),
        requires_args=True,
        min_args=1,
    ),
    CommandDef(
        "panel-split",
        children=("panel-split-h", "panel-split-v", "panel-move", "pane-close", "pane-focus"),
        fixed_args=("h", "v"),
    ),
    CommandDef("panel-split-h", parent="panel-split"),
    CommandDef("panel-split-v", parent="panel-split"),
    CommandDef("panel-move", parent="panel-split", requires_args=True, min_args=1),
    CommandDef("pane-close", parent="panel-split"),
    CommandDef("pane-focus", parent="panel-split", requires_args=True, min_args=1),
    CommandDef("sidebar"),
    CommandDef("thinking"),
    CommandDef("theme", is_picker=True),
    CommandDef("shortcut", children=("shortcut-edit", "shortcut-list", "shortcut-reset")),
    CommandDef("shortcut-edit", parent="shortcut", is_picker=True, min_args=2),
    CommandDef("shortcut-list", parent="shortcut"),
    CommandDef("shortcut-reset", parent="shortcut"),
    CommandDef("lang", is_picker=True),
    CommandDef("date-time", fixed_args=("auto", "24h", "12h", "iso", "dmy", "mdy"), is_picker=True),
    CommandDef("backend-autostart", fixed_args=("on", "off")),
    CommandDef(
        "schedule",
        children=(
            "schedule-list",
            "schedule-add",
            "schedule-edit",
            "schedule-enable",
            "schedule-disable",
            "schedule-delete",
            "schedule-missed",
        ),
    ),
    CommandDef("schedule-list", parent="schedule"),
    CommandDef("schedule-add", parent="schedule", min_args=1),
    CommandDef("schedule-edit", parent="schedule", requires_args=True, min_args=1),
    CommandDef("schedule-enable", parent="schedule", requires_args=True, min_args=1),
    CommandDef("schedule-disable", parent="schedule", requires_args=True, min_args=1),
    CommandDef("schedule-delete", parent="schedule", requires_args=True, min_args=1),
    CommandDef("schedule-missed", parent="schedule", fixed_args=("skip", "run_once")),
    CommandDef("voice", children=("voice-provider", "voice-lang", "voice-file")),
    CommandDef("voice-provider", parent="voice"),
    CommandDef("voice-lang", parent="voice"),
    CommandDef("voice-file", parent="voice", requires_args=True, min_args=1),
    CommandDef("sync"),
    CommandDef("chat-sync"),
    CommandDef("update"),
    CommandDef("tag", children=("tag-add", "tag-list", "tag-remove")),
    CommandDef("tag-add", parent="tag", requires_args=True, min_args=2),
    CommandDef("tag-list", parent="tag"),
    CommandDef("tag-remove", parent="tag", requires_args=True, min_args=1),
    CommandDef("quit"),
)

COMMAND_BY_NAME: dict[str, CommandDef] = {c.name: c for c in COMMANDS}


@lru_cache(maxsize=32)
def _available_commands_cached(cap_key: tuple[str, ...]) -> tuple[CommandDef, ...]:
    cap_set = frozenset(cap_key)
    return tuple(
        c for c in COMMANDS if c.required_capability is None or c.required_capability in cap_set
    )


def available_commands(capabilities: Sequence[str] | None) -> tuple[CommandDef, ...]:
    """Filter commands by focused account capabilities; shows all when no account selected."""
    if not capabilities:
        return COMMANDS
    cap_key = capabilities if isinstance(capabilities, tuple) else tuple(capabilities)
    return _available_commands_cached(cap_key)


@lru_cache(maxsize=32)
def _parent_commands_cached(cap_key: tuple[str, ...] | None) -> tuple[CommandDef, ...]:
    pool = COMMANDS if not cap_key else _available_commands_cached(cap_key)
    return tuple(c for c in pool if c.parent is None)


def parent_commands(capabilities: Sequence[str] | None = None) -> tuple[CommandDef, ...]:
    """Return top-level parent actions (used by `/help` without argument)."""
    if not capabilities:
        return _parent_commands_cached(None)
    cap_key = capabilities if isinstance(capabilities, tuple) else tuple(capabilities)
    return _parent_commands_cached(cap_key)


def match_commands(
    prefix: str,
    *,
    capabilities: Sequence[str] | None = None,
    turn_selection_only: bool = False,
) -> list[CommandDef]:
    """Rank slash commands matching `prefix` for live completion."""
    q = prefix.strip().lower()
    pool = available_commands(capabilities)
    if turn_selection_only:
        pool = tuple(c for c in pool if c.needs_turn_selection)
    if not q:
        return list(pool)
    starts: list[CommandDef] = []
    contains: list[CommandDef] = []
    for c in pool:
        if c.name.startswith(q):
            starts.append(c)
        elif q in c.name:
            contains.append(c)
    return starts + contains


def is_valid_command_name(name: str, *, capabilities: Sequence[str] | None = None) -> bool:
    """Return True only when `name` is an exact enabled slash command."""
    cmd = COMMAND_BY_NAME.get(name.strip().lower())
    if cmd is None:
        return False
    return not (
        capabilities and cmd.required_capability and cmd.required_capability not in capabilities
    )


MULTI_DELETE_COMMANDS: frozenset[str] = frozenset(
    {
        "account-delete",
        "project-delete",
        "chat-delete",
        "schedule-delete",
        "tag-remove",
    }
)


def quote_backtick(value: str) -> str:
    """Wrap `value` cleanly in backticks for slash command arguments."""
    clean = value.replace("`", "'").strip()
    return f"`{clean}`"


def quote_double(value: str) -> str:
    """Wrap `value` in double quotes, escaping internal quotes and backslashes."""
    clean = value.replace("\\", "\\\\").replace('"', '\\"').strip()
    return f'"{clean}"'


def split_command_args_with_quotes(raw: str) -> list[tuple[str, bool]]:
    """Split slash-command text returning `(value, was_quoted)` tuples."""
    tokens: list[tuple[str, bool]] = []
    buf: list[str] = []
    in_tok = False
    was_quoted = False
    quote_char: str | None = None
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if quote_char is not None:
            if ch == "\\" and quote_char != "`" and i + 1 < n and raw[i + 1] == quote_char:
                i += 1
                buf.append(raw[i])
            elif ch == quote_char:
                quote_char = None
            else:
                buf.append(ch)
            i += 1
            continue
        if ch.isspace():
            if in_tok:
                tokens.append(("".join(buf), was_quoted))
                buf.clear()
                in_tok = False
                was_quoted = False
            i += 1
            continue
        if ch in {"`", '"', "'"}:
            quote_char = ch
            in_tok = True
            was_quoted = True
            i += 1
            continue
        if ch == "\\" and i + 1 < n and (raw[i + 1].isspace() or raw[i + 1] in {"`", '"', "'"}):
            i += 1
            buf.append(raw[i])
            in_tok = True
            i += 1
            continue
        buf.append(ch)
        in_tok = True
        i += 1

    if quote_char is not None:
        raise ValueError("No closing quotation")
    if in_tok:
        tokens.append(("".join(buf), was_quoted))
    return tokens


def split_command_args(raw: str) -> list[str]:
    """Split slash-command text supporting backtick (`...`), double, and single quotes."""
    return [val for val, _ in split_command_args_with_quotes(raw)]
