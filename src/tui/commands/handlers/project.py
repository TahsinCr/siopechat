"""Project management and project-scoped chat command handlers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...state import EphemeralCard, PaneState
from ...widgets.picker import PickerModel, PickerOption
from ..entities import (
    disambiguate_entities,
    format_ambiguous_message,
    format_entity_detail,
    resolve_single_entity,
)
from ..flags import parse_flags_for_command
from ._shared import (
    collect_delete_targets,
    confirm_and_run_deletes,
    ensure_compatible_model_for_pane,
    parse_multi_delete_queries,
    refresh_account_chats_cache,
    refresh_account_projects_cache,
    resolve_project,
)

if TYPE_CHECKING:
    from ...app import SiopeApp


def format_projects_card(app: SiopeApp, projects: tuple[Any, ...], chats: tuple[Any, ...]) -> str:
    """Format /help-style projects overview including chat counts per project."""
    if not projects:
        return "(no projects)\n\nRun `/project-create <name>` to create one or `/sync` to refresh."
    counts: dict[str, int] = {}
    for ch in chats:
        if ch.project_id:
            counts[ch.project_id] = counts.get(ch.project_id, 0) + 1
    lines = ["# Projects", ""]
    for p in projects:
        n_chats = counts.get(p.id, 0)
        lines.append(f"- **`{p.name}`** (`{p.id}`) · {n_chats} chat(s)")
    lines.extend(["", "Run `/project-info <project>` for instructions, files, and chats."])
    return "\n".join(lines)


async def _h_project_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    projects = await app.completion_cache.get_all_projects(
        app.backend, prefer_account=pane.account_key
    )
    chats = await app.completion_cache.get_all_chats(
        app.backend, limit_per_account=5000, prefer_account=pane.account_key
    )
    pane.ephemeral_card = EphemeralCard(
        title="Projects", body=format_projects_card(app, projects, chats), kind="help"
    )
    app.sync_ui()


async def _show_project_details_card(app: SiopeApp, pane: PaneState, proj: Any) -> None:
    try:
        fresh_proj = await app.backend.projects.get(proj.id)
    except Exception:
        fresh_proj = proj
    try:
        atts = await app.backend.projects.list_attachments(fresh_proj.id)
    except Exception:
        atts = ()
    proj_chats = await app.completion_cache.get_project_chats(
        app.backend, fresh_proj.account_key, fresh_proj.id
    )
    t = app.lang.t
    lines = [
        f"## `{fresh_proj.name}`",
        "",
        f"- **ID:** `{fresh_proj.id}`",
        f"- **{t('project_label_account')}:** `{fresh_proj.account_key}`",
    ]
    mem_scope = getattr(fresh_proj, "memory_scope", None)
    if mem_scope:
        lines.append(f"- **{t('project_label_memory_scope')}:** `{mem_scope}`")
    if getattr(fresh_proj, "project_only", False):
        lines.append(f"- **{t('project_label_project_only')}:** `{t('yes')}`")
    instructions = (getattr(fresh_proj, "instructions", "") or "").strip()
    lines.extend(
        [
            "",
            f"### {t('project_label_instructions')}",
            instructions if instructions else f"_{t('project_no_instructions')}_",
            "",
            f"### {t('project_label_files')} ({len(atts)})",
        ]
    )
    if atts:
        for a in atts:
            lines.append(f"- `{a.name}` (`{a.id}` · {a.size_bytes} B)")
    else:
        lines.append(f"_{t('project_no_files')}_")
    lines.extend(["", f"### {t('project_label_chats')} ({len(proj_chats)})"])
    if proj_chats:
        for c in proj_chats:
            lines.append(f"- `{c.title}` (`{c.id}`)")
    else:
        lines.append(f"_{t('project_no_chats')}_")
    pane.ephemeral_card = EphemeralCard(
        title=f"{t('project_details_title')}: {fresh_proj.name}",
        body="\n".join(lines),
        kind="help",
    )
    app.sync_ui()


async def _resolve_project_with_flags(
    app: SiopeApp,
    pane: PaneState,
    cmd_name: str,
    args: list[str],
    *,
    all_accounts: bool = False,
    join_positional: bool = False,
) -> tuple[Any | None, list[str]]:
    parsed = parse_flags_for_command(cmd_name, args)
    terms = parsed.positional
    if not terms:
        return None, []
    token = " ".join(terms) if join_positional else terms[0]
    proj = await resolve_project(
        app,
        pane.account_key,
        token,
        all_accounts=all_accounts,
        provider_q=parsed.get("wp"),
        account_q=parsed.get("a"),
    )
    if proj is None and not getattr(app, "_last_resolve_ambiguous", False):
        app.notify_toast(f"Project not found: {token}")
    return proj, terms


async def _open_project_details_picker(app: SiopeApp, pane: PaneState) -> None:
    projects = await app.completion_cache.get_all_projects(
        app.backend, prefer_account=pane.account_key
    )
    if not projects:
        app.notify_toast(app.lang.t("project_none_available"))
        return
    accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    multi_acc = len({p.account_key for p in projects}) > 1
    meta_map = disambiguate_entities(
        projects,
        id_fn=lambda p: p.id,
        name_fn=lambda p: p.name,
        account_fn=lambda p: p.account_key,
    )
    items = [
        PickerOption(
            id=p.id,
            label=p.name,
            detail=format_entity_detail(
                p.account_key,
                acc_labels.get(p.account_key, p.account_key),
                meta_map[p.id],
                multi_acc=multi_acc,
            ),
            payload=p,
        )
        for p in projects
    ]
    app.picker.show_model(
        PickerModel(
            mode="project_select",
            title=app.lang.t("project_details_title"),
            items=items,
            on_accept=lambda opt: app._spawn_bg(_show_project_details_card(app, pane, opt.payload)),
        )
    )


async def _h_project_info(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args:
        if pane.project_id:
            proj = await resolve_project(app, pane.account_key, pane.project_id, all_accounts=True)
            if proj is not None:
                await _show_project_details_card(app, pane, proj)
                return
        await _open_project_details_picker(app, pane)
        return
    proj, _ = await _resolve_project_with_flags(
        app, pane, cmd, args, all_accounts=True, join_positional=True
    )
    if proj is None:
        return
    await _show_project_details_card(app, pane, proj)


async def _h_project_chat_list(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    proj, terms = await _resolve_project_with_flags(
        app, pane, cmd, args, all_accounts=True, join_positional=True
    )
    if not terms:
        app.notify_toast("Usage: /project-chat-list <project>")
        return
    if proj is None:
        return
    proj_chats = await app.completion_cache.get_project_chats(
        app.backend, proj.account_key, proj.id
    )
    lines = [f"# {proj.name} — Chats", ""]
    if proj_chats:
        for ch in proj_chats:
            lines.append(f"- `{ch.title}` (`{ch.id}`)")
    else:
        lines.append("_(no chats in this project)_")
    pane.ephemeral_card = EphemeralCard(
        title=f"Project Chats: {proj.name}", body="\n".join(lines), kind="help"
    )
    app.sync_ui()


async def _h_project_chat_open(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    proj, terms = await _resolve_project_with_flags(app, pane, cmd, args, all_accounts=True)
    if len(terms) < 2:
        app.notify_toast(
            "Usage: /project-chat-open [-wp:<provider>] [-a:<account>] <project> <chat>"
        )
        return
    if proj is None:
        return
    chat_query = " ".join(terms[1:])
    proj_chats = await app.completion_cache.get_project_chats(
        app.backend, proj.account_key, proj.id
    )
    match, ambiguous = resolve_single_entity(
        proj_chats,
        chat_query,
        id_fn=lambda c: c.id,
        name_fn=lambda c: c.title,
        account_fn=lambda c: c.account_key,
    )
    if ambiguous:
        app.notify_toast(
            format_ambiguous_message(
                chat_query,
                ambiguous,
                id_fn=lambda c: c.id,
                name_fn=lambda c: c.title,
                account_fn=lambda c: c.account_key,
            )
        )
        return
    if match is None:
        app.notify_toast(f"Chat not found in {proj.name}: {chat_query}")
        return
    await app.load_chat_into_pane(pane.pane_id, match.id)


async def _h_project_chat_new(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    proj, terms = await _resolve_project_with_flags(app, pane, cmd, args, all_accounts=True)
    if not terms:
        app.notify_toast("Usage: /project-chat-new <project> [title]")
        return
    if proj is None:
        return
    old_chat_id = pane.chat_id
    pane.cancel_background_tasks()
    if old_chat_id and not app.streams.is_streaming(old_chat_id):
        app._spawn_bg(app.backend.chats.evict(old_chat_id))
    new_account: str | None = None
    new_provider: str | None = None
    new_model: Any = pane.model
    new_effort: Any = pane.effort
    if pane.account_key != proj.account_key:
        accounts = await app.completion_cache.get_accounts(app.backend)
        acc = next((a for a in accounts if a.key == proj.account_key), None)
        new_account = proj.account_key
        new_provider = acc.provider if acc is not None else ""
        new_model = acc.default_model if acc is not None else None
        new_effort = acc.default_effort if acc is not None else None
        if new_model is None:
            models = await app.completion_cache.get_models(
                app.backend, proj.account_key, prefer_cache=True
            )
            if models:
                new_model = models[0].id
                new_effort = models[0].default_effort
    pane.reset_conversation(
        account_key=new_account,
        provider=new_provider,
        model=new_model,
        effort=new_effort,
        temporary=False,
        chat_title=" ".join(terms[1:]) if len(terms) > 1 else "",
        project_id=proj.id,
        project_name=proj.name,
    )
    is_project_only = bool(getattr(proj, "project_only", False)) or (
        getattr(proj, "memory_scope", None) in {"project_only", "project_v2"}
    )
    if is_project_only:
        await ensure_compatible_model_for_pane(app, pane, project_only=True)
    app.sync_ui()


async def _h_project_create(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or not args:
        app.notify_toast("Usage: /project-create <name>")
        return
    proj = await app.backend.projects.create(pane.account_key, " ".join(args))
    await refresh_account_projects_cache(app, pane.account_key)
    app.notify_toast(f"Created project {proj.name}.")


async def _h_project_rename(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    terms = parsed.positional
    if len(terms) < 2 or not (pane.account_key or parsed.get("a") or parsed.get("wp")):
        app.notify_toast("Usage: /project-rename <project> <new_name>")
        return
    proj = await resolve_project(
        app,
        pane.account_key,
        terms[0],
        provider_q=parsed.get("wp"),
        account_q=parsed.get("a"),
    )
    if proj is None:
        if not getattr(app, "_last_resolve_ambiguous", False):
            app.notify_toast(f"Project not found: {terms[0]}")
        return
    updated = await app.backend.projects.rename(proj.id, " ".join(terms[1:]))
    for p_state in app.workspace.panes.values():
        if p_state.project_id == proj.id:
            p_state.project_name = updated.name
    await refresh_account_projects_cache(app, proj.account_key)
    app.notify_toast(f"Renamed project to {updated.name}.")
    app.sync_ui()


async def _h_project_delete(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast('Usage: /project-delete "<project>" ["<project2>" ...]')
        return
    parsed = parse_flags_for_command(cmd, args)
    queries = parse_multi_delete_queries(app, cmd, args)
    if not queries:
        return
    projects = await app.completion_cache.get_all_projects(
        app.backend, prefer_account=pane.account_key
    )
    acc_labels: dict[str, str] | None = None
    if parsed.get("a"):
        accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
        acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    targets, not_found, ambiguous = collect_delete_targets(
        list(projects),
        queries,
        id_fn=lambda p: p.id,
        name_fn=lambda p: p.name,
        account_fn=lambda p: p.account_key,
        account_labels=acc_labels,
        provider_q=parsed.get("wp"),
        account_q=parsed.get("a"),
    )

    affected_accounts: set[str] = set()

    async def _delete_one(proj: Any) -> bool:
        await app.backend.projects.delete(proj.id)
        affected_accounts.add(proj.account_key)
        for p_state in app.workspace.panes.values():
            if p_state.project_id == proj.id:
                p_state.project_id = None
                p_state.project_name = None
        return True

    async def _on_done(_deleted: int, _failed: list[str]) -> None:
        for ak in affected_accounts:
            await refresh_account_projects_cache(app, ak)
            await refresh_account_chats_cache(app, ak)
        app.sync_ui()

    await confirm_and_run_deletes(
        app,
        targets,
        not_found=not_found,
        ambiguous=ambiguous,
        force_confirm=True,
        label_fn=lambda p: str(p.name or p.id),
        delete_one=_delete_one,
        on_done=_on_done,
    )


async def _h_project_instructions(
    app: SiopeApp, pane: PaneState, cmd: str, args: list[str]
) -> None:
    parsed = parse_flags_for_command(cmd, args)
    terms = parsed.positional
    if len(terms) < 2 or not (pane.account_key or parsed.get("a") or parsed.get("wp")):
        app.notify_toast("Usage: /project-instructions <project> <text>")
        return
    proj = await resolve_project(
        app, pane.account_key, terms[0], provider_q=parsed.get("wp"), account_q=parsed.get("a")
    )
    if proj is None:
        if not getattr(app, "_last_resolve_ambiguous", False):
            app.notify_toast(f"Project not found: {terms[0]}")
        return
    await app.backend.projects.set_instructions(proj.id, " ".join(terms[1:]))
    await refresh_account_projects_cache(app, proj.account_key)
    app.notify_toast(f"Updated instructions for {proj.name}.")


async def _h_project_files(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    proj, terms = await _resolve_project_with_flags(app, pane, cmd, args, join_positional=True)
    if not terms:
        app.notify_toast("Usage: /project-files <project>")
        return
    if proj is None:
        return
    atts = await app.backend.projects.list_attachments(proj.id)
    lines = [f"- `{a.name}` (`{a.id}` · {a.size_bytes} B)" for a in atts] or ["(no project files)"]
    pane.ephemeral_card = EphemeralCard(
        title=f"Project Files: {proj.name}", body="\n".join(lines), kind="help"
    )
    app.sync_ui()


async def _h_project_attach(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    terms = parsed.positional
    if len(terms) < 2 or not (pane.account_key or parsed.get("a") or parsed.get("wp")):
        app.notify_toast("Usage: /project-attach <project> <path>")
        return
    proj = await resolve_project(
        app, pane.account_key, terms[0], provider_q=parsed.get("wp"), account_q=parsed.get("a")
    )
    if proj is None:
        if not getattr(app, "_last_resolve_ambiguous", False):
            app.notify_toast(f"Project not found: {terms[0]}")
        return
    path = Path(" ".join(terms[1:])).expanduser()
    if not path.exists() or not path.is_file():
        app.notify_toast(f"File not found: {path}")
        return
    await app.backend.projects.add_attachment(proj.id, path, name=path.name)
    app.notify_toast(f"Attached {path.name} to {proj.name}.")


async def _h_project_detach(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    terms = parsed.positional
    if len(terms) < 2 or not (pane.account_key or parsed.get("a") or parsed.get("wp")):
        app.notify_toast("Usage: /project-detach <project> <attachment>")
        return
    proj = await resolve_project(
        app, pane.account_key, terms[0], provider_q=parsed.get("wp"), account_q=parsed.get("a")
    )
    if proj is None:
        if not getattr(app, "_last_resolve_ambiguous", False):
            app.notify_toast(f"Project not found: {terms[0]}")
        return
    target = " ".join(terms[1:])
    atts = await app.backend.projects.list_attachments(proj.id)
    att, _ = resolve_single_entity(atts, target, id_fn=lambda a: a.id, name_fn=lambda a: a.name)
    att_id = att.id if att is not None else target
    att_name = att.name if att is not None else target
    await app.backend.projects.delete_attachment(proj.id, att_id)
    app.notify_toast(f"Detached {att_name} from {proj.name}.")


PROJECT_HANDLERS = {
    "project": _h_project_list,
    "project-list": _h_project_list,
    "project-info": _h_project_info,
    "project-details": _h_project_info,
    "project-chat-list": _h_project_chat_list,
    "project-chat-open": _h_project_chat_open,
    "project-chat-new": _h_project_chat_new,
    "project-create": _h_project_create,
    "project-rename": _h_project_rename,
    "project-delete": _h_project_delete,
    "project-instructions": _h_project_instructions,
    "project-files": _h_project_files,
    "project-attach": _h_project_attach,
    "project-detach": _h_project_detach,
}
