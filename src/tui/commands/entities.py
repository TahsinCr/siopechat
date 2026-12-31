"""Universal entity disambiguation, short-ID formatting, and resolution for accounts/projects/chats."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from .flags import format_flag_value, matches_account_filter, matches_provider_filter
from .registry import quote_backtick

_MIN_SHORT_ID_LEN = 6
_MIN_SUFFIX_QUERY_LEN = 4


def is_project_only(proj: Any) -> bool:
    """Return True when a project is scoped to isolated (project-only) memory."""
    return bool(getattr(proj, "project_only", False)) or (
        getattr(proj, "memory_scope", None) in {"project_only", "project_v2"}
    )


@dataclass(frozen=True, slots=True)
class EntityMeta:
    """Minimal disambiguation metadata computed for a single entity inside a listing."""

    short_suffix: str
    dup_global: bool
    dup_same_account: bool


def entity_id_tail(entity_id: str) -> str:
    """Strip compound prefixes (`acct::proj::notebooks/...`) leaving only the leaf ID."""
    tail = entity_id.rsplit("::", 1)[-1]
    if "/" in tail:
        tail = tail.rsplit("/", 1)[-1]
    return tail.strip()


def _minimal_unique_suffixes(
    ids: Sequence[str], *, min_len: int = _MIN_SHORT_ID_LEN
) -> dict[str, str]:
    tails = {eid: entity_id_tail(eid) for eid in ids}
    out: dict[str, str] = {}
    for eid, tail in tails.items():
        if len(tail) <= min_len:
            same_tail = sum(1 for other in tails.values() if other.lower() == tail.lower())
            out[eid] = tail if same_tail == 1 else eid
            continue
        length = min_len
        while length <= len(tail):
            cand = tail[-length:]
            cand_low = cand.lower()
            if sum(1 for other in tails.values() if other[-length:].lower() == cand_low) == 1:
                out[eid] = cand
                break
            length += 2
        else:
            out[eid] = eid
    return out


def disambiguate_entities(
    items: Sequence[Any],
    *,
    id_fn: Callable[[Any], str],
    name_fn: Callable[[Any], str],
    account_fn: Callable[[Any], str] | None = None,
) -> dict[str, EntityMeta]:
    """Classify name collisions globally and per-account and compute minimal unique ID suffixes."""
    by_name: dict[str, list[Any]] = {}
    for item in items:
        by_name.setdefault((name_fn(item) or "").strip().lower(), []).append(item)

    result: dict[str, EntityMeta] = {}
    for group in by_name.values():
        dup_global = len(group) > 1
        if not dup_global:
            item = group[0]
            eid = id_fn(item)
            tail = entity_id_tail(eid)
            short = tail[-_MIN_SHORT_ID_LEN:] if len(tail) > _MIN_SHORT_ID_LEN else tail
            result[eid] = EntityMeta(short_suffix=short, dup_global=False, dup_same_account=False)
            continue

        by_acc: dict[str, list[Any]] = {}
        for item in group:
            ak = account_fn(item) if account_fn is not None else ""
            by_acc.setdefault(ak, []).append(item)

        for acc_group in by_acc.values():
            dup_same_account = len(acc_group) > 1
            suffixes = _minimal_unique_suffixes([id_fn(it) for it in acc_group])
            for item in acc_group:
                eid = id_fn(item)
                result[eid] = EntityMeta(
                    short_suffix=suffixes[eid],
                    dup_global=True,
                    dup_same_account=dup_same_account,
                )
    return result


def format_entity_detail(
    account_key: str,
    acc_label: str,
    meta: EntityMeta,
    *,
    multi_acc: bool,
    extra: str = "",
) -> str:
    """Format a compact single-line picker detail showing short suffix only on real collisions."""
    parts: list[str] = []
    if extra:
        parts.append(extra)
    if multi_acc or meta.dup_global:
        disp = acc_label or account_key
        if disp:
            parts.append(disp)
    if meta.dup_same_account and meta.short_suffix:
        parts.append(f"…{meta.short_suffix}")
    return " · ".join(parts)


def format_entity_token(
    name: str,
    account_key: str,
    meta: EntityMeta,
    *,
    quote_fn: Callable[[str], str] = quote_backtick,
    include_account_flag: bool = True,
    explicit_account: bool = False,
) -> str:
    """Build the minimal unambiguous command token(s) for an entity.

    - Unique name -> ``quote_fn(name)``
    - Same name on different accounts -> ``quote_fn(name) -a:<account>`` (when allowed)
    - Same name within the same account -> ``quote_fn(<short-id-suffix>)``
    """
    if meta.dup_same_account and meta.short_suffix:
        return quote_fn(meta.short_suffix)
    quoted_name = quote_fn(name)
    if meta.dup_global and include_account_flag and not explicit_account and account_key:
        return f"{quoted_name} -a:{format_flag_value(account_key)}"
    return quoted_name


def entity_matches_query(
    query_low: str,
    *,
    entity_id: str,
    name: str,
    account_key: str = "",
    acc_label: str = "",
    extra_text: str = "",
) -> bool:
    """Return True when ``query_low`` matches name, full ID, ID tail, account, or extra text."""
    if not query_low:
        return True
    q_clean = query_low.lstrip("…")
    if not q_clean:
        return True
    haystack = (
        f"{name} {entity_id} {entity_id_tail(entity_id)} {account_key} {acc_label} {extra_text}"
    ).lower()
    return q_clean in haystack


def filter_by_scope(
    items: Iterable[Any],
    *,
    account_fn: Callable[[Any], str],
    account_labels: dict[str, str] | None = None,
    provider_q: str | None = None,
    account_q: str | None = None,
    fuzzy: bool = False,
) -> list[Any]:
    """Filter items by optional `-wp:` (provider) and `-a:` (account) flags."""
    if not provider_q and not account_q:
        return list(items)
    labels = account_labels or {}
    out: list[Any] = []
    for item in items:
        ak = account_fn(item)
        if not matches_provider_filter(ak, provider_q, fuzzy=fuzzy):
            continue
        if not matches_account_filter(ak, labels.get(ak, ak), account_q, fuzzy=fuzzy):
            continue
        out.append(item)
    return out


def resolve_entities(
    items: Sequence[Any],
    query: str,
    *,
    id_fn: Callable[[Any], str],
    name_fn: Callable[[Any], str],
    account_fn: Callable[[Any], str] | None = None,
    account_labels: dict[str, str] | None = None,
    provider_q: str | None = None,
    account_q: str | None = None,
    fuzzy_filters: bool = False,
) -> list[Any]:
    """Resolve `query` (full ID, name, or short ID suffix) after optional `-wp:`/`-a:` scoping.

    Precedence: exact full ID -> case-insensitive exact name -> unique/matching ID tail suffix
    (minimum 4 characters, optional leading `…` stripped).
    """
    scoped = (
        filter_by_scope(
            items,
            account_fn=account_fn,
            account_labels=account_labels,
            provider_q=provider_q,
            account_q=account_q,
            fuzzy=fuzzy_filters,
        )
        if account_fn is not None and (provider_q or account_q)
        else list(items)
    )
    q = query.strip()
    if not q:
        return []
    q_low = q.lower()
    q_tail = q_low.lstrip("…")
    if q_tail.startswith("..."):
        q_tail = q_tail[3:]

    exact_id = [it for it in scoped if id_fn(it) == q]
    if exact_id:
        return exact_id
    exact_id_ci = [it for it in scoped if id_fn(it).lower() == q_low]
    if exact_id_ci:
        return exact_id_ci
    exact_name = [it for it in scoped if (name_fn(it) or "").strip().lower() == q_low]
    if exact_name:
        return exact_name
    if len(q_tail) >= _MIN_SUFFIX_QUERY_LEN:
        return [
            it
            for it in scoped
            if entity_id_tail(id_fn(it)).lower().endswith(q_tail)
            or id_fn(it).lower().endswith(q_tail)
        ]
    return []


def resolve_single_entity(
    items: Sequence[Any],
    query: str,
    *,
    id_fn: Callable[[Any], str],
    name_fn: Callable[[Any], str],
    account_fn: Callable[[Any], str] | None = None,
    account_labels: dict[str, str] | None = None,
    provider_q: str | None = None,
    account_q: str | None = None,
) -> tuple[Any | None, list[Any]]:
    """Return `(item, [])` when unique, `(None, [])` when missing, or `(None, matches)` when ambiguous."""
    matches = resolve_entities(
        items,
        query,
        id_fn=id_fn,
        name_fn=name_fn,
        account_fn=account_fn,
        account_labels=account_labels,
        provider_q=provider_q,
        account_q=account_q,
    )
    if len(matches) == 1:
        return matches[0], []
    return None, matches


def format_ambiguous_message(
    query: str,
    matches: Sequence[Any],
    *,
    id_fn: Callable[[Any], str],
    account_fn: Callable[[Any], str] | None = None,
    allow_account_flag: bool = True,
) -> str:
    """Build a concise disambiguation toast listing accounts or short ID suffixes."""
    acc_counts: dict[str, int] = {}
    if account_fn is not None:
        for item in matches:
            ak = account_fn(item)
            acc_counts[ak] = acc_counts.get(ak, 0) + 1
    suffixes = _minimal_unique_suffixes([id_fn(it) for it in matches])
    hints: list[str] = []
    for item in matches[:4]:
        eid = id_fn(item)
        if allow_account_flag and account_fn is not None and acc_counts[account_fn(item)] == 1:
            hints.append(f"-a:{format_flag_value(account_fn(item))}")
        elif not allow_account_flag and account_fn is not None and eid == account_fn(item):
            hints.append(f'"{eid}"')
        else:
            hints.append(f'"{suffixes[eid]}"')
    suffix = f" (+{len(matches) - 4})" if len(matches) > 4 else ""
    return f"Multiple matches for '{query}': {', '.join(hints)}{suffix}"
