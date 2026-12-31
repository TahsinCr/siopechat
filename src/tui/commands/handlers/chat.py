"""Chat listing, new/temp/close, pagination, rename, delete, move, and export handlers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import orjson

from ...state import EphemeralCard, PaneState
from ..entities import (
    format_ambiguous_message,
    resolve_entities,
    resolve_single_entity,
)
from ..flags import (
    parse_flags_for_command,
)
from ._shared import (
    collect_delete_targets,
    confirm_and_run_deletes,
    ensure_compatible_model_for_pane,
    parse_multi_delete_queries,
    refresh_account_chats_cache,
    resolve_project,
)

if TYPE_CHECKING:
    from ...app import SiopeApp


async def _h_chat_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    chats = await app.completion_cache.get_all_chats(
        app.backend, limit_per_account=5000, prefer_account=pane.account_key
    )
    projs = await app.completion_cache.get_all_projects(
        app.backend, prefer_account=pane.account_key
    )
    proj_names = {p.id: p.name for p in projs}
    proj_lines: list[str] = []
    general_lines: list[str] = []
    for ch in chats:
        if ch.project_id:
            pname = proj_names.get(ch.project_id, ch.project_id)
            proj_lines.append(f"- **`{ch.title}`** (`{ch.id}`) · ◇ `{pname}`")
        else:
            general_lines.append(f"- **`{ch.title}`** (`{ch.id}`)")
    empty_lbl = app.lang.t("chat_list_empty_section")
    body_lines = [
        f"## {app.lang.t('chat_list_project_heading')}",
        "",
        *(proj_lines or [empty_lbl]),
        "",
        f"## {app.lang.t('chat_list_general_heading')}",
        "",
        *(general_lines or [empty_lbl]),
    ]
    pane.ephemeral_card = EphemeralCard(title="Chats", body="\n".join(body_lines), kind="help")
    app.sync_ui()


async def _h_chat_new(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not pane.account_key:
        app.notify_toast("No active account.")
        return
    is_temp = cmd == "chat-temp"
    old_chat_id = pane.chat_id
    pane.cancel_background_tasks()
    if old_chat_id and not app.streams.is_streaming(old_chat_id):
        app._spawn_bg(app.backend.chats.evict(old_chat_id))
    pane.reset_conversation(
        temporary=is_temp,
        chat_title=" ".join(args) if args else "",
        project_id=None,
        project_name=None,
    )
    if is_temp:
        await ensure_compatible_model_for_pane(app, pane, temporary=True)
    app.sync_ui()
    app.schedule_precreate_chat(pane)


async def _h_chat_close(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    old_chat_id = pane.chat_id
    pane.cancel_background_tasks()
    if old_chat_id and not app.streams.is_streaming(old_chat_id):
        await app.backend.chats.evict(old_chat_id)
    pane.reset_conversation(temporary=False, project_id=None, project_name=None)
    app.sync_ui()


async def _h_chat_older(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if not pane.chat_id or not pane.has_older or pane.oldest_ordinal is None:
        app.notify_toast("No older messages to load.")
        return
    win = await app.backend.chats.open(pane.chat_id, before_ordinal=pane.oldest_ordinal)
    existing_ids = {m.id for m in pane.messages}
    prepended = [m for m in win.messages if m.id not in existing_ids]
    if prepended:
        pane.messages = prepended + pane.messages
    pane.has_older = win.has_older
    pane.oldest_ordinal = win.oldest_ordinal
    app.notify_toast(f"Loaded {len(prepended)} older message(s).")
    app.sync_ui()


async def _h_chat_open(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command("chat-open", args)
    no_project = parsed.has("np")
    project_q = parsed.get("p")
    provider_q = parsed.get("wp")
    account_q = parsed.get("a")
    terms = parsed.positional
    if not terms:
        app.notify_toast(
            "Usage: /chat-open [-np] [-p:<project>] [-wp:<provider>] [-a:<account>] <chat>"
        )
        return
    query_name = " ".join(terms)
    chats = await app.completion_cache.get_all_chats(
        app.backend, limit_per_account=5000, prefer_account=pane.account_key
    )
    acc_labels: dict[str, str] = {}
    if account_q:
        accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
        acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    allowed_proj_ids: set[str] | None = None
    if project_q:
        projs = await app.completion_cache.get_all_projects(
            app.backend, prefer_account=pane.account_key
        )
        matched_projs = resolve_entities(
            projs,
            project_q,
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
            account_labels=acc_labels or None,
            provider_q=provider_q,
            account_q=account_q,
        )
        allowed_proj_ids = {p.id for p in matched_projs}
    filtered = [
        c
        for c in chats
        if (not no_project or not c.project_id)
        and (allowed_proj_ids is None or c.project_id in allowed_proj_ids)
    ]
    match, ambiguous = resolve_single_entity(
        filtered,
        query_name,
        id_fn=lambda c: c.id,
        name_fn=lambda c: c.title,
        account_fn=lambda c: c.account_key,
        account_labels=acc_labels or None,
        provider_q=provider_q,
        account_q=account_q,
    )
    if ambiguous:
        app.notify_toast(
            format_ambiguous_message(
                query_name,
                ambiguous,
                id_fn=lambda c: c.id,
                name_fn=lambda c: c.title,
                account_fn=lambda c: c.account_key,
            )
        )
        return
    if match is None:
        app.notify_toast(f"Chat not found: {query_name}")
        return
    await app.load_chat_into_pane(pane.pane_id, match.id)


async def _h_chat_rename(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.chat_id or not args:
        app.notify_toast("Usage: /chat-rename <title> inside an open chat.")
        return
    updated = await app.backend.chats.rename(pane.chat_id, " ".join(args))
    pane.chat_title = updated.title
    await refresh_account_chats_cache(app, pane.account_key)
    app.notify_toast(f"Renamed chat to {updated.title}.")
    app.sync_ui()


async def _h_chat_delete(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args:
        if not pane.chat_id:
            app.notify_toast("No open chat to delete.")
            return
        if pane.streaming or app.streams.is_pane_streaming(pane):
            await app.cancel_active_stream(pane)
        pane.cancel_background_tasks()
        acc_key = pane.account_key
        proj_id = pane.project_id
        proj_name = pane.project_name
        await app.backend.chats.delete(pane.chat_id)
        pane.reset_conversation(project_id=proj_id, project_name=proj_name)
        await refresh_account_chats_cache(app, acc_key)
        app.notify_toast("Deleted chat.")
        app.sync_ui()
        return

    parsed = parse_flags_for_command(cmd, args)
    queries = parse_multi_delete_queries(app, cmd, args)
    if not queries:
        return
    chats = await app.completion_cache.get_all_chats(
        app.backend, limit_per_account=5000, prefer_account=pane.account_key
    )
    acc_labels: dict[str, str] | None = None
    if parsed.get("a"):
        accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
        acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    project_q = parsed.get("p")
    if parsed.has("np") or project_q:
        allowed_proj_ids: set[str] | None = None
        if project_q:
            projs = await app.completion_cache.get_all_projects(
                app.backend, prefer_account=pane.account_key
            )
            matched_projs = resolve_entities(
                projs,
                project_q,
                id_fn=lambda p: p.id,
                name_fn=lambda p: p.name,
                account_fn=lambda p: p.account_key,
                account_labels=acc_labels,
                provider_q=parsed.get("wp"),
                account_q=parsed.get("a"),
            )
            allowed_proj_ids = {p.id for p in matched_projs}
        chats = tuple(
            c
            for c in chats
            if (not parsed.has("np") or not c.project_id)
            and (allowed_proj_ids is None or c.project_id in allowed_proj_ids)
        )
    targets, not_found, ambiguous = collect_delete_targets(
        list(chats),
        queries,
        id_fn=lambda c: c.id,
        name_fn=lambda c: c.title,
        account_fn=lambda c: c.account_key,
        account_labels=acc_labels,
        provider_q=parsed.get("wp"),
        account_q=parsed.get("a"),
    )

    affected_accounts: set[str] = set()

    async def _delete_one(ch: Any) -> bool:
        for p_state in app.workspace.panes.values():
            if p_state.chat_id == ch.id:
                if p_state.streaming or app.streams.is_pane_streaming(p_state):
                    await app.cancel_active_stream(p_state)
                p_state.cancel_background_tasks()
                p_state.reset_conversation(
                    project_id=p_state.project_id, project_name=p_state.project_name
                )
        await app.backend.chats.delete(ch.id)
        if ch.account_key:
            affected_accounts.add(ch.account_key)
        return True

    async def _on_done(_deleted: int, _failed: list[str]) -> None:
        for ak in affected_accounts:
            await refresh_account_chats_cache(app, ak)
        app.sync_ui()

    await confirm_and_run_deletes(
        app,
        targets,
        not_found=not_found,
        ambiguous=ambiguous,
        force_confirm=False,
        label_fn=lambda c: str(c.title or c.id),
        delete_one=_delete_one,
        on_done=_on_done,
    )


async def _h_chat_move(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not pane.chat_id or not pane.account_key or not args:
        app.notify_toast("Usage: /chat-move <project|none> inside an open chat.")
        return
    parsed = parse_flags_for_command(cmd, args)
    if not parsed.positional:
        app.notify_toast("Usage: /chat-move <project|none> inside an open chat.")
        return
    target = " ".join(parsed.positional).strip()
    proj = await resolve_project(
        app,
        pane.account_key,
        target,
        provider_q=parsed.get("wp"),
        account_q=parsed.get("a"),
    )
    if proj is None:
        if getattr(app, "_last_resolve_ambiguous", False):
            return
        if target.lower() == "none":
            updated = await app.backend.chats.move_to_project(pane.chat_id, None)
            pane.apply_summary(updated, project_name=None)
            await refresh_account_chats_cache(app, pane.account_key)
            app.notify_toast("Removed chat from project.")
            app.sync_ui()
            return
        app.notify_toast(f"Project not found: {target}")
        return
    updated = await app.backend.chats.move_to_project(pane.chat_id, proj.id)
    pane.apply_summary(updated, project_name=proj.name)
    is_project_only = bool(getattr(proj, "project_only", False)) or (
        getattr(proj, "memory_scope", None) in {"project_only", "project_v2"}
    )
    if is_project_only:
        await ensure_compatible_model_for_pane(app, pane, project_only=True)
    await refresh_account_chats_cache(app, pane.account_key)
    app.notify_toast(f"Moved chat to {proj.name}.")
    app.sync_ui()


async def _h_chat_download(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.chat_id:
        app.notify_toast("No open chat to download.")
        return
    raw_fmt = args[0].strip().lower() if args else "json"
    fmt = "markdown" if raw_fmt in {"md", "markdown"} else "json"
    path = Path(await app.backend.downloads.export_chat(pane.chat_id, format=fmt))
    app.completion_cache.invalidate("downloads")
    app.notify_toast(app.lang.t("toast_saved", what=path.name))


async def _h_chat_copy(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if not pane.chat_id:
        app.notify_toast("No open chat to copy.")
        return
    msgs = await app.backend.chats.get_all_messages(pane.chat_id)
    payload = {
        "chat_id": pane.chat_id,
        "title": pane.chat_title,
        "messages": [
            {"ordinal": m.ordinal, "role": m.role, "text": m.text, "model": m.model} for m in msgs
        ],
    }
    app.copy_to_clipboard(orjson.dumps(payload, option=orjson.OPT_INDENT_2).decode("utf-8"))
    app.notify_toast(app.lang.t("toast_copied", what="chat JSON"))


CHAT_HANDLERS = {
    "chat": _h_chat_list,
    "chat-list": _h_chat_list,
    "chat-new": _h_chat_new,
    "chat-temp": _h_chat_new,
    "chat-close": _h_chat_close,
    "chat-older": _h_chat_older,
    "chat-open": _h_chat_open,
    "chat-rename": _h_chat_rename,
    "chat-delete": _h_chat_delete,
    "chat-move": _h_chat_move,
    "chat-download": _h_chat_download,
    "chat-copy": _h_chat_copy,
}
