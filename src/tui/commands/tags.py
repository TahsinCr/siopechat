"""@ context tag query parser, atomic token spans, chained completion, and JSON expansion."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import orjson

# Regex matching one complete chained @tag atom (e.g. @project:`My Proj`@chat:`Demo`@contents)
_SEGMENT_PATTERN = r'@(?:[A-Za-z0-9_]+)(?::(?:`[^`\n]+`|"[^"\n]+"|[^\s@]+))?'
_SEGMENT_RE = re.compile(_SEGMENT_PATTERN)
_TAG_CHAIN_RE = re.compile(rf"(?:{_SEGMENT_PATTERN})+")
_URL_RE = re.compile(r"https?://[^\s<>\"]+")
_BUILTIN_TAG_NAMES = frozenset({"chat", "project", "attach", "artifact", "sources"})

BUILTIN_ROOT_TAGS: tuple[tuple[str, str], ...] = (
    ("chat", "Reference or filter chats (@chat:<query>)"),
    ("project", 'Reference a project (@project:"Name"@chat:...)'),
    ("attach", "Reference previously uploaded user attachments"),
    ("artifact", 'Reference an AI artifact (@artifact:"file"@name|size|hash)'),
    ("sources", "Reference sources discovered in the focused chat"),
)


@dataclass(frozen=True, slots=True)
class TagSegment:
    """Single `@kind[:value]` link inside a tag atom."""

    kind: str
    value: str | None = None


@dataclass(frozen=True, slots=True)
class TagAtom:
    """Validated, accepted `@...` token atom tracked by composer for highlighting & atomic delete."""

    start: int
    end: int
    raw: str
    segments: tuple[TagSegment, ...]


def format_tag_value(value: str) -> str:
    """Always wrap selected tag values cleanly in backticks (`Value`)."""
    clean = value.replace("`", "'").replace('"', "").strip()
    return f"`{clean}`"


def parse_tag_segments(raw: str) -> tuple[TagSegment, ...]:
    """Parse `@a:val@b:val2` chain into typed TagSegments."""
    segments: list[TagSegment] = []
    for match in _SEGMENT_RE.finditer(raw):
        token = match.group(0)[1:]  # strip leading @
        if ":" in token:
            kind, val = token.split(":", 1)
            val = val.strip()
            if len(val) >= 2 and (
                (val[0] == "`" and val[-1] == "`") or (val[0] == '"' and val[-1] == '"')
            ):
                val = val[1:-1]
            segments.append(TagSegment(kind=kind.lower(), value=val))
        else:
            segments.append(TagSegment(kind=token.lower(), value=None))
    return tuple(segments)


def find_urls(text: str) -> list[tuple[int, int]]:
    """Return `(start, end)` spans of http/https URLs in text."""
    return [(m.start(), m.end()) for m in _URL_RE.finditer(text)]


def revalidate_atoms(text: str, accepted_raws: set[str]) -> list[TagAtom]:
    """Locate all still-intact previously accepted `@` atoms inside `text`."""
    if not accepted_raws or "@" not in text:
        return []
    atoms: list[TagAtom] = []
    for match in _TAG_CHAIN_RE.finditer(text):
        raw = match.group(0)
        if raw in accepted_raws:
            atoms.append(
                TagAtom(
                    start=match.start(),
                    end=match.end(),
                    raw=raw,
                    segments=parse_tag_segments(raw),
                )
            )
    return atoms


def atom_at_cursor(atoms: list[TagAtom], cursor: int, *, deleting_backward: bool) -> TagAtom | None:
    """Return an accepted TagAtom if cursor edit touches any character of it (for atomic delete)."""
    for atom in atoms:
        if deleting_backward:
            if atom.start < cursor <= atom.end:
                return atom
        elif atom.start <= cursor < atom.end:
            return atom
    return None


def active_at_query(text: str, cursor: int) -> tuple[int, str, tuple[TagSegment, ...]] | None:
    """Inspect `@` prefix right before cursor for live tag autocomplete or chained suffix completion."""
    before = text[:cursor]
    if not before:
        return None
    # Walk backwards until unquoted whitespace so spaces inside `@project:`My Project`@` stay intact.
    idx = len(before) - 1
    quote_char: str | None = None
    while idx >= 0:
        ch = before[idx]
        if quote_char is not None:
            if ch == quote_char:
                quote_char = None
        elif ch in {'"', "`"}:
            quote_char = ch
        elif ch.isspace():
            break
        idx -= 1
    token_start = idx + 1
    token = before[token_start:]
    if not token.startswith("@"):
        return None
    segs = parse_tag_segments(token[:-1] if token.endswith("@") else token)
    return token_start, token, segs


async def expand_tags_for_send(
    text: str,
    atoms: list[TagAtom],
    *,
    backend: Any,
    account_key: str | None,
    active_chat_id: str | None,
) -> str:
    """Expand accepted `@...` atoms (`@contents`, `@name`, `@size`, user macros) before sending."""
    if not atoms:
        return text

    msg_cache: dict[str, tuple[Any, ...]] = {}
    proj_cache: dict[str, tuple[Any, ...]] = {}
    chat_list_cache: dict[tuple[str, str | None], tuple[Any, ...]] = {}
    out = text
    # Process right-to-left so earlier indices stay valid
    for atom in sorted(atoms, key=lambda a: a.start, reverse=True):
        replacement = await _resolve_atom_expansion(
            atom,
            backend=backend,
            account_key=account_key,
            active_chat_id=active_chat_id,
            msg_cache=msg_cache,
            proj_cache=proj_cache,
            chat_list_cache=chat_list_cache,
        )
        out = out[: atom.start] + replacement + out[atom.end :]
    return out


async def _cached_messages(
    backend: Any, chat_id: str, msg_cache: dict[str, tuple[Any, ...]]
) -> tuple[Any, ...]:
    cached = msg_cache.get(chat_id)
    if cached is not None:
        return cached
    try:
        msgs = tuple(await backend.chats.get_all_messages(chat_id))
    except Exception:
        msgs = ()
    msg_cache[chat_id] = msgs
    return msgs


async def _resolve_atom_expansion(
    atom: TagAtom,
    *,
    backend: Any,
    account_key: str | None,
    active_chat_id: str | None,
    msg_cache: dict[str, tuple[Any, ...]],
    proj_cache: dict[str, tuple[Any, ...]],
    chat_list_cache: dict[tuple[str, str | None], tuple[Any, ...]],
) -> str:
    segs = atom.segments
    if not segs:
        return atom.raw

    # Check user custom tag macro (@<custom_name>)
    if len(segs) == 1 and segs[0].value is None and segs[0].kind not in _BUILTIN_TAG_NAMES:
        try:
            tag = await backend.tags.get(segs[0].kind)
            if tag is not None:
                return tag.value
        except Exception:
            pass
        return atom.raw

    project_name: str | None = None
    chat_title: str | None = None
    artifact_name: str | None = None
    attach_name: str | None = None
    field_mod: str | None = None

    for seg in segs:
        if seg.kind == "project" and seg.value:
            project_name = seg.value
        elif seg.kind == "chat" and seg.value:
            chat_title = seg.value
        elif seg.kind == "artifact" and seg.value:
            artifact_name = seg.value
        elif seg.kind == "attach" and seg.value:
            attach_name = seg.value
        elif seg.kind in {"name", "contents", "size", "hash"}:
            field_mod = seg.kind

    # 1. @chat or @project:"..."@chat:"..." with optional @name | @contents
    if chat_title is not None:
        if field_mod == "contents":
            target_chat_id = await _find_chat_id(
                backend,
                account_key=account_key,
                chat_title=chat_title,
                project_name=project_name,
                proj_cache=proj_cache,
                chat_list_cache=chat_list_cache,
            )
            if target_chat_id is not None:
                msgs = await _cached_messages(backend, target_chat_id, msg_cache)
                payload = [
                    {
                        "ordinal": m.ordinal,
                        "role": m.role,
                        "text": m.text,
                        "model": m.model,
                    }
                    for m in msgs
                ]
                dumped = orjson.dumps(payload, option=orjson.OPT_INDENT_2).decode("utf-8")
                return f"\n```json\n{dumped}\n```\n"
        return chat_title

    # 2. @project:"Name" standalone
    if project_name is not None:
        return project_name

    # 3. @artifact:"file.py"[@name|size|hash]  (NO @attach!)
    if artifact_name is not None:
        if active_chat_id and field_mod in {"size", "hash"}:
            msgs = await _cached_messages(backend, active_chat_id, msg_cache)
            for m in reversed(msgs):
                for art in m.artifacts:
                    if art.name == artifact_name:
                        if field_mod == "size":
                            return f"{art.size_bytes or 0} bytes"
                        if field_mod == "hash":
                            return art.id
        return artifact_name

    # 4. @attach:"file.py"
    if attach_name is not None:
        return attach_name

    # 5. @sources
    if segs[0].kind == "sources" and active_chat_id:
        msgs = await _cached_messages(backend, active_chat_id, msg_cache)
        urls: list[str] = []
        for m in msgs:
            for src in m.sources:
                urls.append(f"- {src.title or src.url}: {src.url}")
        if urls:
            return "\n" + "\n".join(urls)

    return atom.raw


async def _find_chat_id(
    backend: Any,
    *,
    account_key: str | None,
    chat_title: str,
    project_name: str | None,
    proj_cache: dict[str, tuple[Any, ...]],
    chat_list_cache: dict[tuple[str, str | None], tuple[Any, ...]],
) -> str | None:
    if not account_key:
        return None
    proj_id: str | None = None
    if project_name is not None:
        projects = proj_cache.get(account_key)
        if projects is None:
            try:
                projects = tuple(await backend.projects.list(account_key))
            except Exception:
                projects = ()
            proj_cache[account_key] = projects
        pn_low = project_name.lower()
        for p in projects:
            if p.name.lower() == pn_low:
                proj_id = p.id
                break
    list_key = (account_key, proj_id)
    items = chat_list_cache.get(list_key)
    if items is None:
        try:
            page = await backend.chats.list(account_key, project_id=proj_id, limit=5000)
            items = tuple(page.items)
        except Exception:
            items = ()
        chat_list_cache[list_key] = items
    ct_low = chat_title.lower()
    for item in items:
        if item.title.lower() == ct_low:
            return item.id
    return None
