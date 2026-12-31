"""Reusable position-independent flag parser and filter helpers for slash commands."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from .registry import quote_double


def format_flag_value(value: str) -> str:
    """Format a `-flag:<value>` value, double-quoting only when whitespace or quotes occur."""
    cleaned = value.strip()
    if any(ch.isspace() for ch in cleaned) or any(ch in cleaned for ch in ('"', "'", "`")):
        return quote_double(cleaned)
    return cleaned


@dataclass(frozen=True, slots=True)
class FlagSpec:
    """Declarative specification for a command flag (`-np`/`--no-project` or `-a:<val>`/`--account:<val>`)."""

    name: str
    takes_value: bool = False
    long_name: str | None = None
    description_key: str = ""
    choices: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()


FLAG_NO_PROJECT = FlagSpec(
    "np", takes_value=False, long_name="no-project", description_key="flag_desc_np"
)
FLAG_PROJECT = FlagSpec("p", takes_value=True, long_name="project", description_key="flag_desc_p")
FLAG_WEB_PROVIDER = FlagSpec(
    "wp", takes_value=True, long_name="provider", description_key="flag_desc_wp"
)
FLAG_ACCOUNT = FlagSpec("a", takes_value=True, long_name="account", description_key="flag_desc_a")
FLAG_LANG = FlagSpec(
    "lang", takes_value=True, long_name="language", description_key="flag_desc_lang"
)
FLAG_TYPE = FlagSpec(
    "t",
    takes_value=True,
    long_name="type",
    description_key="flag_desc_t",
    choices=("once", "daily", "weekdays", "weekly", "hourly", "cron"),
)
FLAG_WHEN = FlagSpec(
    "w",
    takes_value=True,
    long_name="when",
    description_key="flag_desc_w",
    examples=("03:00", "09:00", "30m", "2h", "1d", "2026-12-25 09:30"),
)
FLAG_PROMPT = FlagSpec("pr", takes_value=True, long_name="prompt", description_key="flag_desc_pr")
FLAG_MODEL = FlagSpec("m", takes_value=True, long_name="model", description_key="flag_desc_m")
FLAG_EFFORT = FlagSpec("e", takes_value=True, long_name="effort", description_key="flag_desc_e")
FLAG_CHAT = FlagSpec("c", takes_value=True, long_name="chat", description_key="flag_desc_c")
FLAG_NEW_CHAT = FlagSpec(
    "nc", takes_value=False, long_name="new-chat", description_key="flag_desc_nc"
)
FLAG_TEMP_CHAT = FlagSpec(
    "tc", takes_value=False, long_name="temp-chat", description_key="flag_desc_tc"
)
FLAG_MISSED = FlagSpec(
    "ms",
    takes_value=True,
    long_name="missed",
    description_key="flag_desc_ms",
    choices=("skip", "run_once"),
)
FLAG_NOTIFY = FlagSpec(
    "n",
    takes_value=True,
    long_name="notify",
    description_key="flag_desc_n",
    choices=("on", "off"),
)

SCOPE_FLAGS: tuple[FlagSpec, ...] = (FLAG_WEB_PROVIDER, FLAG_ACCOUNT)
CHAT_FILTER_FLAGS: tuple[FlagSpec, ...] = (
    FLAG_NO_PROJECT,
    FLAG_PROJECT,
    FLAG_WEB_PROVIDER,
    FLAG_ACCOUNT,
)
ACCOUNT_FILTER_FLAGS: tuple[FlagSpec, ...] = (FLAG_WEB_PROVIDER,)
_SCHEDULE_FLAGS: tuple[FlagSpec, ...] = (
    FLAG_TYPE,
    FLAG_WHEN,
    FLAG_PROMPT,
    FLAG_ACCOUNT,
    FLAG_MODEL,
    FLAG_EFFORT,
    FLAG_CHAT,
    FLAG_NEW_CHAT,
    FLAG_TEMP_CHAT,
    FLAG_MISSED,
    FLAG_NOTIFY,
)

COMMAND_FLAGS: dict[str, tuple[FlagSpec, ...]] = {
    "chat-open": CHAT_FILTER_FLAGS,
    "chat-delete": CHAT_FILTER_FLAGS,
    "chat-move": SCOPE_FLAGS,
    "project-info": SCOPE_FLAGS,
    "project-details": SCOPE_FLAGS,
    "project-chat-list": SCOPE_FLAGS,
    "project-chat-open": SCOPE_FLAGS,
    "project-chat-new": SCOPE_FLAGS,
    "project-rename": SCOPE_FLAGS,
    "project-delete": SCOPE_FLAGS,
    "project-instructions": SCOPE_FLAGS,
    "project-files": SCOPE_FLAGS,
    "project-attach": SCOPE_FLAGS,
    "project-detach": SCOPE_FLAGS,
    "account-update": ACCOUNT_FILTER_FLAGS,
    "account-disable": ACCOUNT_FILTER_FLAGS,
    "account-enable": ACCOUNT_FILTER_FLAGS,
    "account-delete": ACCOUNT_FILTER_FLAGS,
    "account-verify": ACCOUNT_FILTER_FLAGS,
    "account-status": ACCOUNT_FILTER_FLAGS,
    "sync": ACCOUNT_FILTER_FLAGS,
    "voice": (FLAG_LANG,),
    "voice-file": (FLAG_LANG,),
    "schedule-add": _SCHEDULE_FLAGS,
    "schedule-edit": _SCHEDULE_FLAGS,
}


@dataclass(frozen=True, slots=True)
class ParsedFlags:
    """Result of separating flags (in any position) from positional arguments."""

    bools: frozenset[str]
    values: dict[str, str]
    positional: list[str]
    incomplete_flag: str | None = None

    def has(self, name: str) -> bool:
        return name in self.bools

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def format_prefix(self, specs: Sequence[FlagSpec]) -> str:
        """Render active flags in canonical order as a trailing-space prefix for payloads."""
        parts: list[str] = []
        for spec in specs:
            if spec.takes_value:
                val = self.values.get(spec.name)
                if val:
                    parts.append(f"-{spec.name}:{format_flag_value(val)}")
            elif spec.name in self.bools:
                parts.append(f"-{spec.name}")
        return f"{' '.join(parts)} " if parts else ""


def _strip_wrapping_quotes(val: str) -> str:
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {"`", '"', "'"}:
        return val[1:-1].strip()
    return val.strip()


@lru_cache(maxsize=16)
def _compiled_spec_maps(
    specs: tuple[FlagSpec, ...],
) -> tuple[dict[str, str], dict[str, str], tuple[str, ...]]:
    bool_map: dict[str, str] = {}
    value_map: dict[str, str] = {}
    targets: list[str] = []
    for s in specs:
        low_name = s.name.lower()
        target_map = value_map if s.takes_value else bool_map
        target_map[low_name] = low_name
        targets.append(f"-{low_name}:" if s.takes_value else f"-{low_name}")
        if s.long_name:
            low_long = s.long_name.lower()
            target_map[low_long] = low_name
            targets.append(f"--{low_long}:" if s.takes_value else f"--{low_long}")
    return bool_map, value_map, tuple(targets)


def _is_partial_flag(token_low: str, targets: tuple[str, ...]) -> bool:
    if not token_low.startswith("-"):
        return False
    return any(target.startswith(token_low) for target in targets)


def parse_command_flags(
    tokens: Sequence[str],
    specs: Sequence[FlagSpec],
    *,
    allow_partial: bool = False,
) -> ParsedFlags:
    """Extract flags matching `specs` (short `-a:` or long `--account:`) from any position."""
    specs_t = specs if isinstance(specs, tuple) else tuple(specs)
    bool_map, value_map, targets = _compiled_spec_maps(specs_t)

    bools: set[str] = set()
    values: dict[str, str] = {}
    positional: list[str] = []
    incomplete_flag: str | None = None

    cleaned_tokens = [s for tok in tokens if (s := tok.strip())]
    last_idx = len(cleaned_tokens) - 1

    for idx, tok in enumerate(cleaned_tokens):
        if tok[0] != "-":
            positional.append(tok)
            continue
        low = tok.lower()
        if low.startswith("--"):
            body = tok[2:]
            body_low = low[2:]
        else:
            body = tok[1:]
            body_low = low[1:]

        if body_low in bool_map:
            bools.add(bool_map[body_low])
            continue
        if ":" in body:
            prefix, raw_val = body.split(":", 1)
            canon = value_map.get(prefix.lower())
            if canon is not None:
                val = _strip_wrapping_quotes(raw_val)
                if val:
                    values[canon] = val
                elif allow_partial and idx == last_idx:
                    incomplete_flag = tok
                continue
        if allow_partial and idx == last_idx and _is_partial_flag(low, targets):
            incomplete_flag = tok
            continue
        positional.append(tok)

    return ParsedFlags(
        bools=frozenset(bools),
        values=values,
        positional=positional,
        incomplete_flag=incomplete_flag,
    )


def parse_flags_for_command(
    cmd_name: str,
    tokens: Sequence[str],
    *,
    allow_partial: bool = False,
) -> ParsedFlags:
    """Parse flags registered for `cmd_name` (or return all tokens as positional if none)."""
    specs = COMMAND_FLAGS.get(cmd_name.strip().lower(), ())
    if not specs:
        return ParsedFlags(
            bools=frozenset(),
            values={},
            positional=[t.strip() for t in tokens if t.strip()],
        )
    return parse_command_flags(tokens, specs, allow_partial=allow_partial)


def matches_provider_filter(account_key: str, query: str | None, *, fuzzy: bool = True) -> bool:
    if not query:
        return True
    prov = account_key.split(":", 1)[0].lower()
    q = query.strip().lower()
    return prov.startswith(q) if fuzzy else (prov == q or prov.startswith(q))


def matches_account_filter(
    account_key: str, account_label: str, query: str | None, *, fuzzy: bool = True
) -> bool:
    if not query:
        return True
    q = query.strip().lower()
    key_low = account_key.lower()
    lbl_low = (account_label or "").lower()
    if fuzzy:
        return q in key_low or q in lbl_low
    return key_low == q or lbl_low == q or key_low.endswith(f":{q}")
