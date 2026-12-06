"""Chat, project, attachment, artifact, and download argument completers."""

from __future__ import annotations

from collections.abc import Sequence

from ...widgets.picker import PickerModel, PickerOption
from .core import ArgCompleter, ArgCtx, filter_candidates, path_picker, quote_backtick


def parse_chat_open_filters(tokens: Sequence[str]) -> tuple[bool, str | None, list[str]]:
    """Extract `-np` (no-project) and `-p:<provider>` flags from `/chat-open` or `/project-chat-open`."""
    no_project = False
    provider: str | None = None
    terms: list[str] = []
    for tok in tokens:
        stripped = tok.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if low == "-np":
            no_project = True
        elif low.startswith("-p:"):
            prov = low[3:]
            if prov:
                provider = prov
        else:
            terms.append(stripped)
    return no_project, provider, terms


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
        return path_picker(ctx, title="/project-attach file path")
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
    return path_picker(ctx, title="/attach path") if ctx.arg_index == 0 else None


async def _complete_attach_remove(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    cands = [(p.name, str(p), False) for p in ctx.pane.pending_attachments]
    return ctx.make_picker("/attach-remove options", filter_candidates(ctx, cands))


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
                cands.append((art.name, art.mime_type, False))
    return ctx.make_picker(f"/{ctx.cmd_name} options", filter_candidates(ctx, cands))


def _format_filter_prefix(*, no_project: bool = False, provider: str | None = None) -> str:
    flags: list[str] = []
    if no_project:
        flags.append("-np")
    if provider:
        flags.append(f"-p:{provider}")
    return f"{' '.join(flags)} " if flags else ""


async def _complete_chat_open(ctx: ArgCtx) -> PickerModel | None:
    all_tokens = [*ctx.prefix_tokens, *([ctx.raw_q] if ctx.raw_q else [])]
    no_project, provider, terms = parse_chat_open_filters(all_tokens)
    flag_prefix = _format_filter_prefix(no_project=no_project, provider=provider)
    chats = await ctx.app.completion_cache.get_all_chats(
        ctx.app.backend, limit_per_account=5000, prefer_account=ctx.pane.account_key
    )
    projs = await ctx.app.completion_cache.get_all_projects(
        ctx.app.backend, prefer_account=ctx.pane.account_key
    )
    accounts = await ctx.app.completion_cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    multi_acc = len([a for a in accounts if a.enabled]) > 1
    proj_names = {p.id: p.name for p in projs}
    items: list[PickerOption] = []
    for ch in chats:
        if no_project and ch.project_id:
            continue
        ch_prov = ch.account_key.split(":", 1)[0].lower()
        if provider and not ch_prov.startswith(provider):
            continue
        p_name = proj_names.get(ch.project_id, "") if ch.project_id else ""
        acc_label = acc_labels.get(ch.account_key, ch.account_key)
        haystack = f"{ch.title} {p_name} {acc_label} {ch_prov}".lower()
        if any(t.lower() not in haystack for t in terms):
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
                active=(ch.id == ctx.pane.chat_id),
                payload=f"/chat-open {flag_prefix}{quote_backtick(ch.title)}",
            )
        )
    return ctx.make_picker(ctx.app.lang.t("picker_chat_open_hint"), items, limit=None)


async def _complete_project_chat_open(ctx: ArgCtx) -> PickerModel | None:
    projs = await ctx.app.completion_cache.get_all_projects(
        ctx.app.backend, prefer_account=ctx.pane.account_key
    )
    multi_acc = len({p.account_key for p in projs}) > 1
    _, _, non_flag_prefix = parse_chat_open_filters(ctx.prefix_tokens)
    all_tokens = [*ctx.prefix_tokens, *([ctx.raw_q] if ctx.raw_q else [])]
    _, provider, terms = parse_chat_open_filters(all_tokens)
    flag_prefix = _format_filter_prefix(provider=provider)

    if not non_flag_prefix:
        items = []
        for p in projs:
            p_prov = p.account_key.split(":", 1)[0].lower()
            if provider and not p_prov.startswith(provider):
                continue
            haystack = f"{p.name} {p.id} {p.account_key}".lower()
            if any(t.lower() not in haystack for t in terms):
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
    proj = next(
        (
            p
            for p in projs
            if (not provider or p.account_key.split(":", 1)[0].lower().startswith(provider))
            and (p.id == proj_target or p.name.lower() == proj_target.lower())
        ),
        None,
    )
    if proj is None:
        return None
    proj_chats = await ctx.app.completion_cache.get_project_chats(
        ctx.app.backend, proj.account_key, proj.id
    )
    chat_terms = terms[1:] if terms and terms[0].lower() == proj_target.lower() else terms
    items = []
    for ch in proj_chats:
        ch_prov = ch.account_key.split(":", 1)[0].lower()
        if provider and not ch_prov.startswith(provider):
            continue
        haystack = f"{ch.title} {ch.id}".lower()
        if any(t.lower() not in haystack for t in chat_terms):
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


CHAT_PROJECT_COMPLETERS: dict[str, ArgCompleter] = {
    "chat-open": _complete_chat_open,
    "chat-move": _complete_project_cmd,
    "project-info": _complete_project_cmd,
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
