"""Live `/` command and `@tag` completion picker builders."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...widgets.picker import PickerModel, PickerOption
from ..registry import COMMAND_BY_NAME, match_commands
from ..tags import BUILTIN_ROOT_TAGS, active_at_query, format_tag_value
from .account_system import ACCOUNT_SYSTEM_COMPLETERS
from .chat_project import CHAT_PROJECT_COMPLETERS
from .core import ArgCompleter, ArgCtx, filter_candidates, split_arg_tail

if TYPE_CHECKING:
    from ...app import SiopeApp

_ARG_COMPLETERS: dict[str, ArgCompleter] = {
    **ACCOUNT_SYSTEM_COMPLETERS,
    **CHAT_PROJECT_COMPLETERS,
}


async def build_slash_picker(app: SiopeApp, text: str, cursor: int) -> PickerModel | None:
    """Build live inline `/` command or argument completion picker above composer."""
    if not text.startswith("/") or "\n" in text:
        return None
    before = text[:cursor]
    if not before or " " not in before:
        prefix = before[1:]
        pane = app.workspace.focused
        caps = app.capabilities_for(pane.account_key)
        matches = match_commands(
            prefix,
            capabilities=caps,
            turn_selection_only=(pane.selected_turn_index is not None),
        )
        if not matches:
            return None
        items = [
            PickerOption(
                id=cmd.name,
                label=f"/{cmd.name}",
                detail=app.lang.cmd(cmd.name).desc,
                right_hint=app.shortcuts.key_for(cmd.name),
                payload=f"/{cmd.name}",
            )
            for cmd in matches
        ]
        return PickerModel(
            mode="ac_slash",
            title="Commands",
            items=items,
            replace_span=(0, len(before)),
        )

    cmd_part, arg_tail = before[1:].split(" ", 1)
    cmd_name = cmd_part.strip().lower()
    tokens, trailing_space = split_arg_tail(arg_tail)
    arg_index = len(tokens) if trailing_space else max(0, len(tokens) - 1)
    raw_q = "" if trailing_space or not tokens else tokens[-1]
    ctx = ArgCtx(
        app=app,
        pane=app.workspace.focused,
        cmd_name=cmd_name,
        before=before,
        arg_index=arg_index,
        q=raw_q.lower(),
        raw_q=raw_q,
        tokens=tokens,
        prefix_tokens=tokens if trailing_space else tokens[:-1],
    )
    handler = _ARG_COMPLETERS.get(cmd_name)
    if handler is not None:
        return await handler(ctx)

    cmd_def = COMMAND_BY_NAME.get(cmd_name)
    if cmd_def is not None and cmd_def.fixed_args and arg_index == 0:
        cands = [(arg, "", False) for arg in cmd_def.fixed_args]
        return ctx.make_picker(f"/{cmd_name} options", filter_candidates(ctx, cands))
    return None


async def build_at_picker(app: SiopeApp, text: str, cursor: int) -> PickerModel | None:
    """Build live `@` tag / chained `@project:"..."@chat:"..."` autocomplete picker."""
    query = active_at_query(text, cursor)
    if query is None:
        return None
    token_start, raw_token, segs = query
    if raw_token in app.composer.accepted_tag_raws:
        return None
    pane = app.workspace.focused

    if raw_token.endswith("@") and segs:
        last = segs[-1]
        chain_opts: list[tuple[str, str]] = []
        if last.kind == "project" and last.value:
            chain_opts = [("chat:", f"Select chat inside {last.value}")]
        elif last.kind == "chat" and last.value:
            chain_opts = [
                ("name", "Insert chat title"),
                ("contents", "Embed full chat JSON on send"),
            ]
        elif last.kind == "artifact" and last.value:
            chain_opts = [
                ("name", "Insert artifact filename"),
                ("size", "Insert artifact size"),
                ("hash", "Insert artifact id/hash"),
            ]
        if not chain_opts:
            return None
        prefix_base = raw_token[:-1]
        return PickerModel(
            mode="ac_tag_chain",
            title="Chain @ tag",
            items=[
                PickerOption(
                    id=suffix,
                    label=f"@{suffix}",
                    detail=desc,
                    payload=f"{prefix_base}@{suffix}",
                )
                for suffix, desc in chain_opts
            ],
            replace_span=(token_start, cursor),
            is_tag=True,
        )

    if ":" in raw_token:
        before_colon, val_prefix = raw_token.rsplit(":", 1)
        kind = before_colon.split("@")[-1].lower()
        q = val_prefix.strip('"').lower()
        base_chain = raw_token[: raw_token.rfind("@")]
        options: list[PickerOption] = []

        if kind == "project" and pane.account_key:
            for p in await app.completion_cache.get_projects(app.backend, pane.account_key):
                if not q or q in p.name.lower():
                    options.append(
                        PickerOption(
                            id=p.id,
                            label=p.name,
                            detail="project",
                            payload=f"{base_chain}@project:{format_tag_value(p.name)}",
                        )
                    )
        elif kind == "chat" and pane.account_key:
            proj_name = next((s.value for s in segs if s.kind == "project" and s.value), None)
            proj_id: str | None = None
            if proj_name:
                projs = await app.completion_cache.get_projects(app.backend, pane.account_key)
                match_p = next((p for p in projs if p.name.lower() == proj_name.lower()), None)
                proj_id = match_p.id if match_p else None
            chats = (
                await app.completion_cache.get_project_chats(app.backend, pane.account_key, proj_id)
                if proj_id
                else await app.completion_cache.get_chats(app.backend, pane.account_key, limit=5000)
            )
            for ch in chats:
                if not q or q in ch.title.lower():
                    options.append(
                        PickerOption(
                            id=ch.id,
                            label=ch.title,
                            detail="chat",
                            payload=f"{base_chain}@chat:{format_tag_value(ch.title)}",
                        )
                    )
        elif kind in {"artifact", "attach"}:
            seen: set[str] = set()
            for msg in reversed(pane.messages):
                pool = msg.artifacts if kind == "artifact" else msg.attachments
                for entry in pool:
                    if entry.name in seen or (q and q not in entry.name.lower()):
                        continue
                    seen.add(entry.name)
                    options.append(
                        PickerOption(
                            id=entry.id,
                            label=entry.name,
                            detail=entry.mime_type if kind == "artifact" else "uploaded file",
                            payload=f"{base_chain}@{kind}:{format_tag_value(entry.name)}",
                        )
                    )

        if not options:
            return None
        return PickerModel(
            mode="ac_tag_value",
            title=f"@{kind} matches",
            items=options[:10],
            replace_span=(token_start, cursor),
            is_tag=True,
        )

    prefix = raw_token[1:].lower()
    root_items: list[PickerOption] = []
    for name, desc in BUILTIN_ROOT_TAGS:
        if not prefix or prefix in name:
            insertion = f"@{name}:" if name != "sources" else "@sources"
            root_items.append(
                PickerOption(id=name, label=f"@{name}", detail=desc, payload=insertion)
            )
    for custom in await app.completion_cache.get_tags(app.backend):
        if not prefix or prefix in custom.name.lower():
            root_items.append(
                PickerOption(
                    id=custom.name,
                    label=f"@{custom.name}",
                    detail=custom.value[:48],
                    payload=f"@{custom.name}",
                )
            )
    if not root_items:
        return None
    return PickerModel(
        mode="ac_tag_root",
        title="Context @ Tags",
        items=root_items[:10],
        replace_span=(token_start, cursor),
        is_tag=True,
    )
