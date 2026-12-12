"""Reusable position-independent flag parser and filter helpers for slash commands."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .registry import quote_backtick


@dataclass(frozen=True, slots=True)
class FlagSpec:
    """Declarative specification for a command flag (`-np` or `-wp:<value>`)."""

    name: str
    takes_value: bool = False


FLAG_NO_PROJECT = FlagSpec("np", takes_value=False)
FLAG_PROJECT = FlagSpec("p", takes_value=True)
FLAG_WEB_PROVIDER = FlagSpec("wp", takes_value=True)
FLAG_ACCOUNT = FlagSpec("a", takes_value=True)
FLAG_LANG = FlagSpec("lang", takes_value=True)

COMMAND_FLAGS: dict[str, tuple[FlagSpec, ...]] = {
    "chat-open": (FLAG_NO_PROJECT, FLAG_PROJECT, FLAG_WEB_PROVIDER, FLAG_ACCOUNT),
    "project-chat-open": (FLAG_WEB_PROVIDER, FLAG_ACCOUNT),
    "voice": (FLAG_LANG,),
    "voice-file": (FLAG_LANG,),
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
                    formatted = quote_backtick(val) if " " in val else val
                    parts.append(f"-{spec.name}:{formatted}")
            elif spec.name in self.bools:
                parts.append(f"-{spec.name}")
        return f"{' '.join(parts)} " if parts else ""


def _strip_wrapping_quotes(val: str) -> str:
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {"`", '"', "'"}:
        return val[1:-1].strip()
    return val.strip()


def _is_partial_flag(token_low: str, specs: Sequence[FlagSpec]) -> bool:
    if not token_low.startswith("-"):
        return False
    for spec in specs:
        target = f"-{spec.name}:" if spec.takes_value else f"-{spec.name}"
        if target.startswith(token_low):
            return True
    return False


def parse_command_flags(
    tokens: Sequence[str],
    specs: Sequence[FlagSpec],
    *,
    allow_partial: bool = False,
) -> ParsedFlags:
    """Extract flags matching `specs` from any position in `tokens`."""
    bool_names = {s.name.lower() for s in specs if not s.takes_value}
    value_names = {s.name.lower() for s in specs if s.takes_value}

    bools: set[str] = set()
    values: dict[str, str] = {}
    positional: list[str] = []
    incomplete_flag: str | None = None

    cleaned_tokens = [tok.strip() for tok in tokens if tok.strip()]
    last_idx = len(cleaned_tokens) - 1

    for idx, tok in enumerate(cleaned_tokens):
        low = tok.lower()
        if low.startswith("-") and low[1:] in bool_names:
            bools.add(low[1:])
            continue
        if low.startswith("-") and ":" in tok:
            prefix, raw_val = tok[1:].split(":", 1)
            flag_name = prefix.lower()
            if flag_name in value_names:
                val = _strip_wrapping_quotes(raw_val)
                if val:
                    values[flag_name] = val
                elif allow_partial and idx == last_idx:
                    incomplete_flag = tok
                continue
        if allow_partial and idx == last_idx and _is_partial_flag(low, specs):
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
    return key_low == q or lbl_low == q or key_low.endswith(f":{q}") or q in key_low


def matches_project_filter(
    project_id: str | None, project_name: str, query: str | None, *, fuzzy: bool = True
) -> bool:
    if not query:
        return True
    if not project_id:
        return False
    q = query.strip().lower()
    pid_low = project_id.lower()
    pname_low = project_name.lower()
    if fuzzy:
        return q in pname_low or q in pid_low
    return pname_low == q or pid_low == q or q in pname_low
