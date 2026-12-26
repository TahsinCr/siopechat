"""Project management and project-scoped chat command handlers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...state import EphemeralCard, PaneState
from ..flags import (
    matches_account_filter,
    matches_provider_filter,
    parse_flags_for_command,
)
from ._shared import (
    ensure_compatible_model_for_pane,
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


async def _h_project_info(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /project-info <project>")
        return
    target = " ".join(args)
    proj = await resolve_project(app, pane.account_key, target, all_accounts=True)
    if proj is None:
        app.notify_toast(f"Project not found: {target}")
        return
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
    lines = [
        f"## `{fresh_proj.name}`",
        "",
        f"- **ID:** `{fresh_proj.id}`",
        f"- **Instructions:** {fresh_proj.instructions or '_(none)_'}",
        "",
        "### Files",
    ]
    if atts:
        for a in atts:
            lines.append(f"- `{a.name}` (`{a.id}` · {a.size_bytes} B)")
    else:
        lines.append("- _(no files)_")
    lines.extend(["", "### Chats"])
    if proj_chats:
        for c in proj_chats:
            lines.append(f"- `{c.title}` (`{c.id}`)")
    else:
        lines.append("- _(no chats)_")
    pane.ephemeral_card = EphemeralCard(
        title=f"Project: {fresh_proj.name}", body="\n".join(lines), kind="help"
    )
    app.sync_ui()


async def _h_project_chat_list(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /project-chat-list <project>")
        return
    target = " ".join(args)
    proj = await resolve_project(app, pane.account_key, target, all_accounts=True)
    if proj is None:
        app.notify_toast(f"Project not found: {target}")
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


async def _h_project_chat_open(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command("project-chat-open", args)
    provider_q = parsed.get("wp")
    account_q = parsed.get("a")
    terms = parsed.positional
    if len(terms) < 2:
        app.notify_toast(
            "Usage: /project-chat-open [-wp:<provider>] [-a:<account>] <project> <chat>"
        )
        return
    if provider_q or account_q:
        all_projs = await app.completion_cache.get_all_projects(
            app.backend, prefer_account=pane.account_key
        )
        acc_labels: dict[str, str] = {}
        if account_q:
            accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
            acc_labels = {a.key: (a.label or a.provider) for a in accounts}
        proj_tok = terms[0]
        proj = next(
            (
                p
                for p in all_projs
                if matches_provider_filter(p.account_key, provider_q, fuzzy=False)
                and matches_account_filter(
                    p.account_key,
                    acc_labels.get(p.account_key, p.account_key),
                    account_q,
                    fuzzy=False,
                )
                and (p.id == proj_tok or p.name.lower() == proj_tok.lower())
            ),
            None,
        )
    else:
        proj = await resolve_project(app, pane.account_key, terms[0], all_accounts=True)
    if proj is None:
        app.notify_toast(f"Project not found: {terms[0]}")
        return
    chat_query = " ".join(terms[1:])
    proj_chats = await app.completion_cache.get_project_chats(
        app.backend, proj.account_key, proj.id
    )
    match = next(
        (c for c in proj_chats if c.id == chat_query or c.title.lower() == chat_query.lower()),
        None,
    )
    if match is None:
        app.notify_toast(f"Chat not found in {proj.name}: {chat_query}")
        return
    await app.load_chat_into_pane(pane.pane_id, match.id)


async def _h_project_chat_new(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /project-chat-new <project> [title]")
        return
    proj = await resolve_project(app, pane.account_key, args[0], all_accounts=True)
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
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
        chat_title=" ".join(args[1:]) if len(args) > 1 else "",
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


async def _h_project_rename(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or len(args) < 2:
        app.notify_toast("Usage: /project-rename <project> <new_name>")
        return
    proj = await resolve_project(app, pane.account_key, args[0])
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    updated = await app.backend.projects.rename(proj.id, " ".join(args[1:]))
    for p_state in app.workspace.panes.values():
        if p_state.project_id == proj.id:
            p_state.project_name = updated.name
    await refresh_account_projects_cache(app, pane.account_key)
    app.notify_toast(f"Renamed project to {updated.name}.")
    app.sync_ui()


async def _h_project_delete(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or not args:
        app.notify_toast("Usage: /project-delete <project>")
        return
    target = " ".join(args)
    proj = await resolve_project(app, pane.account_key, target)
    if proj is None:
        app.notify_toast(f"Project not found: {target}")
        return
    await app.backend.projects.delete(proj.id)
    for p_state in app.workspace.panes.values():
        if p_state.project_id == proj.id:
            p_state.project_id = None
            p_state.project_name = None
    await refresh_account_projects_cache(app, pane.account_key)
    await refresh_account_chats_cache(app, pane.account_key)
    app.notify_toast(f"Deleted project {proj.name}.")
    app.sync_ui()


async def _h_project_instructions(
    app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]
) -> None:
    if not pane.account_key or len(args) < 2:
        app.notify_toast("Usage: /project-instructions <project> <text>")
        return
    proj = await resolve_project(app, pane.account_key, args[0])
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    await app.backend.projects.set_instructions(proj.id, " ".join(args[1:]))
    await refresh_account_projects_cache(app, pane.account_key)
    app.notify_toast(f"Updated instructions for {proj.name}.")


async def _h_project_files(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or not args:
        app.notify_toast("Usage: /project-files <project>")
        return
    proj = await resolve_project(app, pane.account_key, " ".join(args))
    if proj is None:
        app.notify_toast(f"Project not found: {' '.join(args)}")
        return
    atts = await app.backend.projects.list_attachments(proj.id)
    lines = [f"- `{a.name}` (`{a.id}` · {a.size_bytes} B)" for a in atts] or ["(no project files)"]
    pane.ephemeral_card = EphemeralCard(
        title=f"Project Files: {proj.name}", body="\n".join(lines), kind="help"
    )
    app.sync_ui()


async def _h_project_attach(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or len(args) < 2:
        app.notify_toast("Usage: /project-attach <project> <path>")
        return
    proj = await resolve_project(app, pane.account_key, args[0])
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    path = Path(" ".join(args[1:])).expanduser()
    if not path.exists() or not path.is_file():
        app.notify_toast(f"File not found: {path}")
        return
    await app.backend.projects.add_attachment(proj.id, path, name=path.name)
    app.notify_toast(f"Attached {path.name} to {proj.name}.")


async def _h_project_detach(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or len(args) < 2:
        app.notify_toast("Usage: /project-detach <project> <attachment>")
        return
    proj = await resolve_project(app, pane.account_key, args[0])
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    target = " ".join(args[1:])
    atts = await app.backend.projects.list_attachments(proj.id)
    att = next((a for a in atts if a.id == target or a.name.lower() == target.lower()), None)
    att_id = att.id if att is not None else target
    att_name = att.name if att is not None else target
    await app.backend.projects.delete_attachment(proj.id, att_id)
    app.notify_toast(f"Detached {att_name} from {proj.name}.")


PROJECT_HANDLERS = {
    "project": _h_project_list,
    "project-list": _h_project_list,
    "project-info": _h_project_info,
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
