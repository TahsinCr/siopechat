"""Chat, project, attachment, artifact, and download argument completers."""

from __future__ import annotations

from ...widgets.picker import PickerModel, PickerOption
from ..flags import (
    COMMAND_FLAGS,
    matches_account_filter,
    matches_provider_filter,
    parse_flags_for_command,
)
from .core import ArgCompleter, ArgCtx, filter_candidates, path_picker, quote_backtick, quote_double


async def _complete_project_cmd(ctx: ArgCtx) -> PickerModel | None:
    if ctx.cmd_name == "chat-move":
        if not ctx.pane.account_key:
            return None
        projects = await ctx.app.completion_cache.get_projects(
            ctx.app.backend, ctx.pane.account_key
        )
    else:
        projects = await ctx.app.completion_cache.get_all_projects(
            ctx.app.backend, prefer_account=ctx.pane.account_key
        )
    if not projects:
        return None
    multi_acc = len({p.account_key for p in projects}) > 1
    if ctx.cmd_name == "project-delete":
        name_counts: dict[str, int] = {}
        for p in projects:
            nl = (p.name or "").lower()
            name_counts[nl] = name_counts.get(nl, 0) + 1
        already = {t.strip("\"`'").lower() for t in ctx.prefix_tokens}
        prefix = ctx.before if not ctx.raw_q else ctx.before[: len(ctx.before) - len(ctx.raw_q)]
        items: list[PickerOption] = []
        for p in projects:
            is_dup = name_counts.get((p.name or "").lower(), 0) > 1
            if p.id.lower() in already or (not is_dup and (p.name or "").lower() in already):
                continue
            if ctx.q and ctx.q not in (p.name or "").lower() and ctx.q not in p.id.lower():
                continue
            token = p.id if is_dup else p.name
            items.append(
                PickerOption(
                    id=p.id,
                    label=p.name,
                    detail=f"{p.account_key} · {p.id}" if (multi_acc or is_dup) else p.id,
                    payload=f"{prefix}{quote_double(token)}",
                )
            )
        model = ctx.make_picker('/project-delete "<project>"', items, limit=None)
        if model is not None:
            model.no_trailing_space = True
        return model
    if ctx.arg_index == 0:
        cands = [
            (p.name, f"{p.account_key} · {p.id}" if multi_acc else p.id, True) for p in projects
        ]
        return ctx.make_picker(
            f"/{ctx.cmd_name} options",
            filter_candidates(ctx, cands, always_backtick=True),
            limit=None,
        )
    if ctx.cmd_name == "project-attach" and ctx.arg_index == 1:
        return await path_picker(ctx, title="/project-attach file path")
    if ctx.cmd_name == "project-detach" and ctx.arg_index == 1 and ctx.tokens:
        proj_q = ctx.tokens[0].lower()
        proj = next(
            (p for p in projects if p.id == ctx.tokens[0] or p.name.lower() == proj_q), None
        )
        if proj is None:
            return None
        try:
            atts = await ctx.app.backend.projects.list_attachments(proj.id)
        except Exception:
            atts = ()
        cands = [(a.name, a.id, True) for a in atts]
        return ctx.make_picker(
            f"/project-detach ({proj.name})",
            filter_candidates(ctx, cands, always_backtick=True),
        )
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
    all_tokens = [*ctx.prefix_tokens, *([ctx.raw_q] if ctx.raw_q else [])]
    parsed = parse_flags_for_command("chat-open", all_tokens, allow_partial=True)
    no_project = parsed.has("np")
    project_q_low = (parsed.get("p") or "").strip().lower()
    provider_q_low = (parsed.get("wp") or "").strip().lower()
    account_q_low = (parsed.get("a") or "").strip().lower()
    term_lows = tuple(t.lower() for t in parsed.positional)
    flag_prefix = parsed.format_prefix(COMMAND_FLAGS["chat-open"])

    cache = ctx.app.completion_cache
    chats = await cache.get_all_chats(
        ctx.app.backend, limit_per_account=5000, prefer_account=ctx.pane.account_key
    )
    projs = await cache.get_all_projects(ctx.app.backend, prefer_account=ctx.pane.account_key)
    accounts = await cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    acc_labels_low = {k: v.lower() for k, v in acc_labels.items()}
    acc_provs_low = {a.key: a.key.split(":", 1)[0].lower() for a in accounts}
    acc_keys_low = {a.key: a.key.lower() for a in accounts}
    multi_acc = sum(1 for a in accounts if a.enabled) > 1
    proj_names = {p.id: p.name for p in projs}
    proj_names_low = {p.id: p.name.lower() for p in projs}
    active_chat_id = ctx.pane.chat_id
    payload_head = f"/chat-open {flag_prefix}"

    items: list[PickerOption] = []
    for ch in chats:
        pid = ch.project_id
        if no_project and pid:
            continue
        p_name = proj_names.get(pid, "") if pid else ""
        if project_q_low:
            if not pid:
                continue
            if (
                project_q_low not in proj_names_low.get(pid, "")
                and project_q_low not in pid.lower()
            ):
                continue
        ak = ch.account_key
        ch_prov = acc_provs_low.get(ak)
        if ch_prov is None:
            ch_prov = ak.split(":", 1)[0].lower()
            acc_provs_low[ak] = ch_prov
        if provider_q_low and not ch_prov.startswith(provider_q_low):
            continue
        acc_label = acc_labels.get(ak, ak)
        if account_q_low:
            ak_low = acc_keys_low.get(ak)
            if ak_low is None:
                ak_low = ak.lower()
                acc_keys_low[ak] = ak_low
            lbl_low = acc_labels_low.get(ak, ak_low)
            if account_q_low not in ak_low and account_q_low not in lbl_low:
                continue
        if term_lows:
            haystack = f"{ch.title} {p_name} {acc_label} {ch_prov}".lower()
            if any(t not in haystack for t in term_lows):
                continue
        if p_name:
            detail = f"◇ {p_name} · {acc_label}" if multi_acc else f"◇ {p_name}"
        else:
            detail = f"{acc_label} · {ch.id}" if multi_acc else ch.id
        items.append(
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=detail,
                active=(ch.id == active_chat_id),
                payload=f"{payload_head}{quote_backtick(ch.title)}",
            )
        )
    return ctx.make_picker(ctx.app.lang.t("picker_chat_open_hint"), items, limit=None)


async def _complete_project_chat_open(ctx: ArgCtx) -> PickerModel | None:
    cache = ctx.app.completion_cache
    projs = await cache.get_all_projects(ctx.app.backend, prefer_account=ctx.pane.account_key)
    accounts = await cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    multi_acc = len({p.account_key for p in projs}) > 1

    non_flag_prefix = parse_flags_for_command(
        "project-chat-open", ctx.prefix_tokens, allow_partial=False
    ).positional
    all_tokens = [*ctx.prefix_tokens, *([ctx.raw_q] if ctx.raw_q else [])]
    parsed = parse_flags_for_command("project-chat-open", all_tokens, allow_partial=True)
    provider_q = parsed.get("wp")
    account_q = parsed.get("a")
    term_lows = tuple(t.lower() for t in parsed.positional)
    flag_prefix = parsed.format_prefix(COMMAND_FLAGS["project-chat-open"])

    if not non_flag_prefix:
        items = []
        for p in projs:
            if not matches_provider_filter(p.account_key, provider_q, fuzzy=True):
                continue
            acc_label = acc_labels.get(p.account_key, p.account_key)
            if not matches_account_filter(p.account_key, acc_label, account_q, fuzzy=True):
                continue
            if term_lows:
                haystack = f"{p.name} {p.id} {p.account_key} {acc_label}".lower()
                if any(t not in haystack for t in term_lows):
                    continue
            items.append(
                PickerOption(
                    id=p.id,
                    label=p.name,
                    detail=f"{p.account_key} · {p.id}" if multi_acc else p.id,
                    payload=f"/project-chat-open {flag_prefix}{quote_backtick(p.name)}",
                )
            )
        return ctx.make_picker(ctx.app.lang.t("picker_project_chat_open_hint"), items, limit=None)

    proj_target = non_flag_prefix[0]
    proj_target_low = proj_target.lower()
    proj = next(
        (
            p
            for p in projs
            if matches_provider_filter(p.account_key, provider_q, fuzzy=True)
            and matches_account_filter(
                p.account_key, acc_labels.get(p.account_key, p.account_key), account_q, fuzzy=True
            )
            and (p.id == proj_target or p.name.lower() == proj_target_low)
        ),
        None,
    )
    if proj is None:
        return None
    proj_chats = await cache.get_project_chats(ctx.app.backend, proj.account_key, proj.id)
    chat_term_lows = term_lows[1:] if term_lows and term_lows[0] == proj_target_low else term_lows
    items = []
    for ch in proj_chats:
        if not matches_provider_filter(ch.account_key, provider_q, fuzzy=True):
            continue
        acc_label = acc_labels.get(ch.account_key, ch.account_key)
        if not matches_account_filter(ch.account_key, acc_label, account_q, fuzzy=True):
            continue
        if chat_term_lows:
            haystack = f"{ch.title} {ch.id}".lower()
            if any(t not in haystack for t in chat_term_lows):
                continue
        items.append(
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=f"{proj.account_key} · {ch.id}" if multi_acc else ch.id,
                active=(ch.id == ctx.pane.chat_id),
                payload=(
                    f"/project-chat-open {flag_prefix}{quote_backtick(proj.name)} "
                    f"{quote_backtick(ch.title)}"
                ),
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
    chats = await ctx.app.completion_cache.get_all_chats(
        ctx.app.backend, limit_per_account=5000, prefer_account=ctx.pane.account_key
    )
    if not chats:
        return None
    title_counts: dict[str, int] = {}
    for ch in chats:
        tl = (ch.title or "").lower()
        title_counts[tl] = title_counts.get(tl, 0) + 1
    already = {t.strip("\"`'").lower() for t in ctx.prefix_tokens}
    multi_acc = len({ch.account_key for ch in chats}) > 1
    prefix = ctx.before if not ctx.raw_q else ctx.before[: len(ctx.before) - len(ctx.raw_q)]
    items: list[PickerOption] = []
    for ch in chats:
        is_dup = title_counts.get((ch.title or "").lower(), 0) > 1
        if ch.id.lower() in already or (not is_dup and (ch.title or "").lower() in already):
            continue
        if ctx.q and ctx.q not in (ch.title or "").lower() and ctx.q not in ch.id.lower():
            continue
        token = ch.id if is_dup else ch.title
        items.append(
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=f"{ch.account_key} · {ch.id}" if (multi_acc or is_dup) else ch.id,
                active=(ch.id == ctx.pane.chat_id),
                payload=f"{prefix}{quote_double(token)}",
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
