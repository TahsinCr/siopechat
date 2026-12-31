"""Chat, project, attachment, artifact, and download argument completers."""

from __future__ import annotations

from typing import Any

from ...widgets.picker import PickerModel, PickerOption
from ..entities import (
    disambiguate_entities,
    entity_matches_query,
    filter_by_scope,
    format_entity_detail,
    format_entity_token,
    resolve_single_entity,
)
from ..flags import COMMAND_FLAGS, parse_flags_for_command
from .core import ArgCompleter, ArgCtx, filter_candidates, path_picker, quote_backtick, quote_double


def _parsed_for_cmd(ctx: ArgCtx) -> tuple[Any, Any, str]:
    specs = COMMAND_FLAGS.get(ctx.cmd_name, ())
    all_tokens = [*ctx.prefix_tokens, *([ctx.raw_q] if ctx.raw_q else [])]
    parsed_prefix = parse_flags_for_command(ctx.cmd_name, ctx.prefix_tokens, allow_partial=False)
    parsed_all = parse_flags_for_command(ctx.cmd_name, all_tokens, allow_partial=True)
    return parsed_prefix, parsed_all, parsed_all.format_prefix(specs)


async def _complete_project_cmd(ctx: ArgCtx) -> PickerModel | None:
    cache = ctx.app.completion_cache
    parsed_prefix, parsed_all, flag_prefix = _parsed_for_cmd(ctx)
    provider_q = parsed_all.get("wp")
    account_q = parsed_all.get("a")
    pos_prefix = parsed_prefix.positional
    pos_all = parsed_all.positional
    term_lows = tuple(t.lower() for t in pos_all)
    explicit_acc = bool(account_q)

    if ctx.cmd_name == "chat-move" and not (provider_q or account_q):
        if not ctx.pane.account_key:
            return None
        projects = await cache.get_projects(ctx.app.backend, ctx.pane.account_key)
    else:
        projects = await cache.get_all_projects(
            ctx.app.backend, prefer_account=ctx.pane.account_key
        )
    if not projects:
        return None

    accounts = await cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    scoped = filter_by_scope(
        projects,
        account_fn=lambda p: p.account_key,
        account_labels=acc_labels,
        provider_q=provider_q,
        account_q=account_q,
        fuzzy=True,
    )
    meta_map = disambiguate_entities(
        scoped,
        id_fn=lambda p: p.id,
        name_fn=lambda p: p.name,
        account_fn=lambda p: p.account_key,
    )
    multi_acc = len({p.account_key for p in scoped}) > 1

    if ctx.cmd_name == "project-delete":
        already = {t.strip("\"`'").lower() for t in pos_prefix}
        prefix = ctx.before if not ctx.raw_q else ctx.before[: len(ctx.before) - len(ctx.raw_q)]
        items: list[PickerOption] = []
        for p in scoped:
            meta = meta_map[p.id]
            name_low = (p.name or "").lower()
            if (
                p.id.lower() in already
                or meta.short_suffix.lower() in already
                or (not meta.dup_global and name_low in already)
            ):
                continue
            acc_lbl = acc_labels.get(p.account_key, p.account_key)
            if not entity_matches_query(
                ctx.q, entity_id=p.id, name=p.name, account_key=p.account_key, acc_label=acc_lbl
            ):
                continue
            token = format_entity_token(
                p.name,
                p.account_key,
                meta,
                quote_fn=quote_double,
                include_account_flag=True,
                explicit_account=explicit_acc,
            )
            items.append(
                PickerOption(
                    id=p.id,
                    label=p.name,
                    detail=format_entity_detail(p.account_key, acc_lbl, meta, multi_acc=multi_acc),
                    payload=f"{prefix}{token}",
                )
            )
        model = ctx.make_picker('/project-delete "<project>"', items, limit=None)
        if model is not None:
            model.no_trailing_space = True
        return model

    if not pos_prefix:
        items = []
        for p in scoped:
            acc_lbl = acc_labels.get(p.account_key, p.account_key)
            meta = meta_map[p.id]
            if term_lows and any(
                not entity_matches_query(
                    t, entity_id=p.id, name=p.name, account_key=p.account_key, acc_label=acc_lbl
                )
                for t in term_lows
            ):
                continue
            token = format_entity_token(
                p.name,
                p.account_key,
                meta,
                quote_fn=quote_backtick,
                include_account_flag=True,
                explicit_account=explicit_acc,
            )
            items.append(
                PickerOption(
                    id=p.id,
                    label=p.name,
                    detail=format_entity_detail(p.account_key, acc_lbl, meta, multi_acc=multi_acc),
                    payload=f"/{ctx.cmd_name} {flag_prefix}{token}",
                )
            )
        return ctx.make_picker(f"/{ctx.cmd_name} options", items, limit=None)

    if ctx.cmd_name == "project-attach" and len(pos_prefix) == 1:
        return await path_picker(ctx, title="/project-attach file path")
    if ctx.cmd_name == "project-detach" and len(pos_prefix) == 1:
        proj, _ = resolve_single_entity(
            scoped,
            pos_prefix[0],
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
            account_labels=acc_labels,
            provider_q=provider_q,
            account_q=account_q,
        )
        if proj is None:
            return None
        try:
            atts = await ctx.app.backend.projects.list_attachments(proj.id)
        except Exception:
            atts = ()
        att_meta = disambiguate_entities(atts, id_fn=lambda a: a.id, name_fn=lambda a: a.name)
        items = [
            PickerOption(
                id=a.id,
                label=a.name,
                detail=f"…{att_meta[a.id].short_suffix}" if att_meta[a.id].dup_global else "",
                payload=ctx.payload(
                    format_entity_token(a.name, "", att_meta[a.id], include_account_flag=False)
                ),
            )
            for a in atts
            if entity_matches_query(ctx.q, entity_id=a.id, name=a.name)
        ]
        return ctx.make_picker(f"/project-detach ({proj.name})", items)
    return None


async def _complete_attach(ctx: ArgCtx) -> PickerModel | None:
    return await path_picker(ctx, title="/attach path") if ctx.arg_index == 0 else None


async def _complete_attach_remove(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    cands = [(p.name, str(p), True) for p in ctx.pane.pending_attachments]
    return ctx.make_picker("/attach-remove options", filter_candidates(ctx, cands, limit=10))


async def _complete_attach_download(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    seen: set[str] = set()
    cands: list[tuple[str, str, bool]] = []
    for msg in reversed(ctx.pane.messages):
        for att in msg.attachments:
            if att.name not in seen:
                seen.add(att.name)
                cands.append((att.name, att.mime_type, True))
    if ctx.pane.chat_id:
        try:
            for uatt in await ctx.app.backend.downloads.list_chat_attachments(ctx.pane.chat_id):
                if uatt.name not in seen:
                    seen.add(uatt.name)
                    cands.append((uatt.name, uatt.mime_type, True))
        except Exception:
            pass
    return ctx.make_picker("/attach-download options", filter_candidates(ctx, cands))


async def _complete_artifact(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    seen: set[str] = set()
    cands: list[tuple[str, str, bool]] = []
    for msg in reversed(ctx.pane.messages):
        for art in msg.artifacts:
            if art.name not in seen:
                seen.add(art.name)
                cands.append((art.name, art.mime_type, True))
    return ctx.make_picker(f"/{ctx.cmd_name} options", filter_candidates(ctx, cands, limit=10))


async def _complete_chat_open(ctx: ArgCtx) -> PickerModel | None:
    _, parsed, flag_prefix = _parsed_for_cmd(ctx)
    no_project = parsed.has("np")
    project_q_low = (parsed.get("p") or "").strip().lower()
    provider_q = parsed.get("wp")
    account_q = parsed.get("a")
    explicit_acc = bool(account_q)
    term_lows = tuple(t.lower() for t in parsed.positional)

    cache = ctx.app.completion_cache
    chats = await cache.get_all_chats(
        ctx.app.backend, limit_per_account=5000, prefer_account=ctx.pane.account_key
    )
    projs = await cache.get_all_projects(ctx.app.backend, prefer_account=ctx.pane.account_key)
    accounts = await cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    proj_names = {p.id: p.name for p in projs}
    proj_names_low = {p.id: p.name.lower() for p in projs}
    multi_acc = sum(1 for a in accounts if a.enabled) > 1
    active_chat_id = ctx.pane.chat_id
    payload_head = f"/chat-open {flag_prefix}"

    scoped = [
        ch
        for ch in filter_by_scope(
            chats,
            account_fn=lambda c: c.account_key,
            account_labels=acc_labels,
            provider_q=provider_q,
            account_q=account_q,
            fuzzy=True,
        )
        if not (no_project and ch.project_id)
        and (
            not project_q_low
            or (
                ch.project_id
                and (
                    project_q_low in proj_names_low.get(ch.project_id, "")
                    or project_q_low in ch.project_id.lower()
                )
            )
        )
    ]
    meta_map = disambiguate_entities(
        scoped, id_fn=lambda c: c.id, name_fn=lambda c: c.title, account_fn=lambda c: c.account_key
    )
    items: list[PickerOption] = []
    for ch in scoped:
        p_name = proj_names.get(ch.project_id, "") if ch.project_id else ""
        acc_lbl = acc_labels.get(ch.account_key, ch.account_key)
        if term_lows and any(
            not entity_matches_query(
                t,
                entity_id=ch.id,
                name=ch.title,
                account_key=ch.account_key,
                acc_label=acc_lbl,
                extra_text=p_name,
            )
            for t in term_lows
        ):
            continue
        meta = meta_map[ch.id]
        extra = f"◇ {p_name}" if p_name else ""
        token = format_entity_token(
            ch.title,
            ch.account_key,
            meta,
            quote_fn=quote_backtick,
            include_account_flag=True,
            explicit_account=explicit_acc,
        )
        items.append(
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=format_entity_detail(
                    ch.account_key, acc_lbl, meta, multi_acc=multi_acc, extra=extra
                ),
                active=(ch.id == active_chat_id),
                payload=f"{payload_head}{token}",
            )
        )
    return ctx.make_picker(ctx.app.lang.t("picker_chat_open_hint"), items, limit=None)


async def _complete_project_chat_open(ctx: ArgCtx) -> PickerModel | None:
    cache = ctx.app.completion_cache
    projs = await cache.get_all_projects(ctx.app.backend, prefer_account=ctx.pane.account_key)
    accounts = await cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}

    parsed_prefix, parsed_all, flag_prefix = _parsed_for_cmd(ctx)
    provider_q = parsed_all.get("wp")
    account_q = parsed_all.get("a")
    explicit_acc = bool(account_q)
    non_flag_prefix = parsed_prefix.positional
    term_lows = tuple(t.lower() for t in parsed_all.positional)

    scoped_projs = filter_by_scope(
        projs,
        account_fn=lambda p: p.account_key,
        account_labels=acc_labels,
        provider_q=provider_q,
        account_q=account_q,
        fuzzy=True,
    )
    proj_meta = disambiguate_entities(
        scoped_projs,
        id_fn=lambda p: p.id,
        name_fn=lambda p: p.name,
        account_fn=lambda p: p.account_key,
    )
    multi_acc = len({p.account_key for p in scoped_projs}) > 1

    if not non_flag_prefix:
        items = []
        for p in scoped_projs:
            acc_lbl = acc_labels.get(p.account_key, p.account_key)
            if term_lows and any(
                not entity_matches_query(
                    t, entity_id=p.id, name=p.name, account_key=p.account_key, acc_label=acc_lbl
                )
                for t in term_lows
            ):
                continue
            meta = proj_meta[p.id]
            token = format_entity_token(
                p.name,
                p.account_key,
                meta,
                quote_fn=quote_backtick,
                include_account_flag=True,
                explicit_account=explicit_acc,
            )
            items.append(
                PickerOption(
                    id=p.id,
                    label=p.name,
                    detail=format_entity_detail(p.account_key, acc_lbl, meta, multi_acc=multi_acc),
                    payload=f"/project-chat-open {flag_prefix}{token}",
                )
            )
        return ctx.make_picker(ctx.app.lang.t("picker_project_chat_open_hint"), items, limit=None)

    proj_target = non_flag_prefix[0]
    proj, _ = resolve_single_entity(
        scoped_projs,
        proj_target,
        id_fn=lambda p: p.id,
        name_fn=lambda p: p.name,
        account_fn=lambda p: p.account_key,
        account_labels=acc_labels,
        provider_q=provider_q,
        account_q=account_q,
    )
    if proj is None:
        return None
    proj_chats = await cache.get_project_chats(ctx.app.backend, proj.account_key, proj.id)
    chat_meta = disambiguate_entities(
        proj_chats,
        id_fn=lambda c: c.id,
        name_fn=lambda c: c.title,
        account_fn=lambda c: c.account_key,
    )
    proj_token = format_entity_token(
        proj.name,
        proj.account_key,
        proj_meta[proj.id],
        quote_fn=quote_backtick,
        include_account_flag=False,
        explicit_account=True,
    )
    chat_term_lows = (
        term_lows[1:] if term_lows and term_lows[0] == proj_target.lower() else term_lows
    )
    acc_lbl = acc_labels.get(proj.account_key, proj.account_key)
    items = []
    for ch in proj_chats:
        if chat_term_lows and any(
            not entity_matches_query(
                t, entity_id=ch.id, name=ch.title, account_key=ch.account_key, acc_label=acc_lbl
            )
            for t in chat_term_lows
        ):
            continue
        c_meta = chat_meta[ch.id]
        chat_token = format_entity_token(
            ch.title,
            ch.account_key,
            c_meta,
            quote_fn=quote_backtick,
            include_account_flag=False,
            explicit_account=True,
        )
        items.append(
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=format_entity_detail(proj.account_key, acc_lbl, c_meta, multi_acc=multi_acc),
                active=(ch.id == ctx.pane.chat_id),
                payload=f"/project-chat-open {flag_prefix}{proj_token} {chat_token}",
            )
        )
    return ctx.make_picker(f"/project-chat-open ({proj.name})", items, limit=None)


async def _complete_download_remove(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    dls = await ctx.app.completion_cache.get_downloads(ctx.app.backend)
    items = [
        PickerOption(
            id=d.id,
            label=d.name,
            detail=f"{d.id} · {d.size_bytes} B",
            payload=ctx.payload(d.id),
        )
        for d in dls
        if not ctx.q or ctx.q in d.id.lower() or ctx.q in d.name.lower()
    ]
    return ctx.make_picker("/download-remove options", items)


async def _complete_chat_delete(ctx: ArgCtx) -> PickerModel | None:
    parsed_prefix, parsed_all, _ = _parsed_for_cmd(ctx)
    no_project = parsed_all.has("np")
    project_q_low = (parsed_all.get("p") or "").strip().lower()
    provider_q = parsed_all.get("wp")
    account_q = parsed_all.get("a")
    explicit_acc = bool(account_q)

    cache = ctx.app.completion_cache
    chats = await cache.get_all_chats(
        ctx.app.backend, limit_per_account=5000, prefer_account=ctx.pane.account_key
    )
    if not chats:
        return None
    projs = await cache.get_all_projects(ctx.app.backend, prefer_account=ctx.pane.account_key)
    accounts = await cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    proj_names = {p.id: p.name for p in projs}
    proj_names_low = {p.id: p.name.lower() for p in projs}

    scoped = [
        ch
        for ch in filter_by_scope(
            chats,
            account_fn=lambda c: c.account_key,
            account_labels=acc_labels,
            provider_q=provider_q,
            account_q=account_q,
            fuzzy=True,
        )
        if not (no_project and ch.project_id)
        and (
            not project_q_low
            or (
                ch.project_id
                and (
                    project_q_low in proj_names_low.get(ch.project_id, "")
                    or project_q_low in ch.project_id.lower()
                )
            )
        )
    ]
    meta_map = disambiguate_entities(
        scoped, id_fn=lambda c: c.id, name_fn=lambda c: c.title, account_fn=lambda c: c.account_key
    )
    already = {t.strip("\"`'").lower() for t in parsed_prefix.positional}
    multi_acc = len({ch.account_key for ch in scoped}) > 1
    prefix = ctx.before if not ctx.raw_q else ctx.before[: len(ctx.before) - len(ctx.raw_q)]
    items: list[PickerOption] = []
    for ch in scoped:
        meta = meta_map[ch.id]
        if (
            ch.id.lower() in already
            or meta.short_suffix.lower() in already
            or (not meta.dup_global and (ch.title or "").lower() in already)
        ):
            continue
        acc_lbl = acc_labels.get(ch.account_key, ch.account_key)
        p_name = proj_names.get(ch.project_id, "") if ch.project_id else ""
        if not entity_matches_query(
            ctx.q,
            entity_id=ch.id,
            name=ch.title,
            account_key=ch.account_key,
            acc_label=acc_lbl,
            extra_text=p_name,
        ):
            continue
        token = format_entity_token(
            ch.title,
            ch.account_key,
            meta,
            quote_fn=quote_double,
            include_account_flag=True,
            explicit_account=explicit_acc,
        )
        items.append(
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=format_entity_detail(
                    ch.account_key,
                    acc_lbl,
                    meta,
                    multi_acc=multi_acc,
                    extra=f"◇ {p_name}" if p_name else "",
                ),
                active=(ch.id == ctx.pane.chat_id),
                payload=f"{prefix}{token}",
            )
        )
    model = ctx.make_picker('/chat-delete "<chat>"', items, limit=None)
    if model is not None:
        model.no_trailing_space = True
    return model


CHAT_PROJECT_COMPLETERS: dict[str, ArgCompleter] = {
    "chat-open": _complete_chat_open,
    "chat-delete": _complete_chat_delete,
    "chat-move": _complete_project_cmd,
    "project-info": _complete_project_cmd,
    "project-details": _complete_project_cmd,
    "project-chat-list": _complete_project_cmd,
    "project-chat-open": _complete_project_chat_open,
    "project-chat-new": _complete_project_cmd,
    "project-rename": _complete_project_cmd,
    "project-delete": _complete_project_cmd,
    "project-instructions": _complete_project_cmd,
    "project-files": _complete_project_cmd,
    "project-attach": _complete_project_cmd,
    "project-detach": _complete_project_cmd,
    "attach": _complete_attach,
    "attach-remove": _complete_attach_remove,
    "attach-download": _complete_attach_download,
    "artifact-open": _complete_artifact,
    "artifact-download": _complete_artifact,
    "download-remove": _complete_download_remove,
}
