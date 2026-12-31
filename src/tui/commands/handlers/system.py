"""System, UI, navigation, shortcut, sync, update, @tag, and /search command handlers."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.resources
import platform
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ... import __version__
from ...lang import available_locales
from ...shortcuts import (
    EFFORT_NAV_ACTIONS,
    LOCKED_KEY_DESCRIPTIONS,
    PANE_NAV_ACTIONS,
    SYSTEM_LOCKED_KEYS,
    is_bindable_action,
    normalize_key,
)
from ...state import EphemeralCard, PaneState
from ...theme import available_theme_names
from ...updater import check_package_update, is_msi_install, stage_msi_update_sync
from ..flags import matches_provider_filter, parse_flags_for_command
from ..registry import COMMAND_BY_NAME, parent_commands
from ._shared import (
    confirm_and_run_deletes,
    parse_multi_delete_queries,
    resolve_account_key,
)

if TYPE_CHECKING:
    from ...app import SiopeApp


def format_help_overview(app: SiopeApp) -> str:
    """Render parent-only /help reference showing child actions cleanly."""
    pane = app.workspace.focused
    caps = app.capabilities_for(pane.account_key)
    parents = parent_commands(caps)
    lines = ["# SiopeChat v2 Actions", ""]
    for cmd in parents:
        doc = app.lang.cmd(cmd.name)
        sc = app.shortcuts.key_for(cmd.name)
        sc_note = f" `[{sc}]`" if sc else ""
        lines.append(f"- **`/{cmd.name}`**{sc_note} — {doc.desc}")
        if cmd.children:
            visible_children = [
                f"`/{child}`"
                for child in cmd.children
                if (cdef := COMMAND_BY_NAME.get(child)) is not None
                and (
                    cdef.required_capability is None or not caps or cdef.required_capability in caps
                )
            ]
            if visible_children:
                lines.append(f"  - Children: {', '.join(visible_children)}")
    lines.append("")
    lines.append("Run `/help <action>` for arguments, shortcut, and usage variants.")
    return "\n".join(lines)


def format_help_detail(app: SiopeApp, action_name: str) -> str | None:
    """Render detailed help card for a parent or child action."""
    clean = action_name.strip().lstrip("/").lower()
    cmd = COMMAND_BY_NAME.get(clean)
    if cmd is None:
        return None
    doc = app.lang.cmd(clean)
    sc = app.shortcuts.key_for(clean)
    lines = [
        f"## `/{clean}`",
        "",
        doc.desc,
        "",
        f"- **Arguments:** `{doc.args or 'none'}`",
        f"- **Shortcut:** `{sc or 'unassigned'}`",
    ]
    if cmd.parent:
        lines.append(f"- **Parent:** `/{cmd.parent}`")
    if cmd.children:
        lines.append(f"- **Children:** {', '.join(f'`/{c}`' for c in cmd.children)}")
    if doc.usage:
        lines.append("")
        lines.append("**Usage examples:**")
        for u in doc.usage:
            lines.append(f"- `{u}`")
    return "\n".join(lines)


def format_shortcuts_card(app: SiopeApp) -> str:
    """Render full /help-style shortcut reference with customizable and locked bindings."""
    unassigned = app.lang.t("shortcut_unassigned")
    lines: list[str] = [
        f"# {app.lang.t('shortcuts_card_title')}",
        "",
        f"## {app.lang.t('shortcuts_locked_heading')}",
        "",
    ]
    for key_label, fallback_desc in LOCKED_KEY_DESCRIPTIONS.items():
        desc = app.lang.t(f"shortcut_key_{key_label}")
        if desc == f"shortcut_key_{key_label}":
            desc = fallback_desc
        lines.append(f"- **`{key_label}`** — {desc}")

    lines.extend(["", f"## {app.lang.t('shortcuts_pane_heading')}", ""])
    for act in PANE_NAV_ACTIONS:
        bound = app.shortcuts.key_for(act) or unassigned
        act_desc = app.lang.t(f"shortcut_act_{act}")
        lines.append(f"- **`{act}`** `[{bound}]` — {act_desc}")

    lines.extend(["", f"## {app.lang.t('shortcuts_effort_heading')}", ""])
    for act in EFFORT_NAV_ACTIONS:
        bound = app.shortcuts.key_for(act) or unassigned
        act_desc = app.lang.t(f"shortcut_act_{act}")
        lines.append(f"- **`{act}`** `[{bound}]` — {act_desc}")

    lines.extend(["", f"## {app.lang.t('shortcuts_action_heading')}", ""])
    for cmd in COMMAND_BY_NAME.values():
        if cmd.name in {"help", "shortcut"}:
            continue
        bound = app.shortcuts.key_for(cmd.name) or unassigned
        desc = app.lang.cmd(cmd.name).desc
        lines.append(f"- **`/{cmd.name}`** `[{bound}]` — {desc}")

    lines.extend(["", app.lang.t("shortcuts_footer_hint")])
    return "\n".join(lines)


async def _h_help(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args and pane.ephemeral_card is not None and pane.ephemeral_card.kind == "help":
        pane.ephemeral_card = None
        app.sync_ui()
        return
    if args:
        detail = format_help_detail(app, args[0])
        if detail is None:
            app.notify_toast(f"Unknown action: /{args[0]}")
            return
        pane.ephemeral_card = EphemeralCard(
            title=f"Help: /{args[0].lstrip('/')}", body=detail, kind="help"
        )
    else:
        pane.ephemeral_card = EphemeralCard(
            title="SiopeChat Actions (/help)", body=format_help_overview(app), kind="help"
        )
    app.sync_ui()


async def _h_date_time(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    from ...datetime_fmt import DATE_TIME_FORMATS

    if not args:
        app.pickers.open_date_time_picker()
        return
    fmt = args[0].strip().lower()
    if fmt not in DATE_TIME_FORMATS:
        app.notify_toast(f"Usage: /date-time <{'|'.join(DATE_TIME_FORMATS)}>")
        return
    app.set_date_time_format(fmt)


def load_changelog_markdown() -> str | None:
    """Load English CHANGELOG.md from workspace root or packaged tui data."""
    repo_changelog = Path(__file__).resolve().parents[4] / "CHANGELOG.md"
    if repo_changelog.is_file():
        return repo_changelog.read_text(encoding="utf-8")
    with contextlib.suppress(Exception):
        asset = importlib.resources.files("tui").joinpath("CHANGELOG.md")
        if asset.is_file():
            return asset.read_text(encoding="utf-8")
    return None


def open_news_card(app: SiopeApp, pane: PaneState) -> bool:
    """Display CHANGELOG.md in an ephemeral Markdown card matching /help."""
    content = load_changelog_markdown()
    if not content:
        app.notify_toast(app.lang.t("news_not_found"))
        return False
    pane.ephemeral_card = EphemeralCard(
        title=app.lang.t("news_card_title"),
        body=content,
        kind="help",
    )
    return True


async def _h_news(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if open_news_card(app, pane):
        app.sync_ui()


async def _h_quit(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.action_quit()


async def _h_split(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    direction = (
        "v" if (cmd == "panel-split-v" or (args and args[0].lower().startswith("v"))) else "h"
    )
    await app.split_focused(direction)


async def _h_pane_close(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.close_focused_pane()


async def _h_pane_focus(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /pane-focus <0..9>")
        return
    try:
        idx = int(args[0])
    except ValueError:
        app.notify_toast("Usage: /pane-focus <0..9>")
        return
    if app.workspace.focus_index(idx):
        app.sync_ui()
    else:
        app.notify_toast(f"Pane #{idx} does not exist.")


async def _h_panel_move(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    ids = app.workspace.pane_ids()
    if len(ids) < 2:
        app.notify_toast(app.lang.t("toast_panel_swap_need_two"))
        return
    if not args or len(args) > 2:
        app.notify_toast("Usage: /panel-move <index> [index2]")
        return
    try:
        indices = [int(a) for a in args]
    except ValueError:
        app.notify_toast("Usage: /panel-move <index> [index2]")
        return
    if len(indices) == 1:
        cur_idx = ids.index(app.workspace.focused_id) if app.workspace.focused_id in ids else 0
        idx_a, idx_b = cur_idx, indices[0]
    else:
        idx_a, idx_b = indices[0], indices[1]
    if not (0 <= idx_a < len(ids) and 0 <= idx_b < len(ids)):
        app.notify_toast(f"Pane index out of range (0..{len(ids) - 1}).")
        return
    await app.swap_panes_by_index(idx_a, idx_b)


async def _h_sidebar(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.action_toggle_sidebar()


async def _h_thinking(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.action_toggle_thinking()


async def _h_collapse_prompts(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    pane.collapse_prompts = not pane.collapse_prompts
    app.sync_ui()


async def _h_chat_top(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    view = app.grid.pane_views.get(pane.pane_id)
    if view is not None:
        view.scroll_home(animate=False)


async def _h_chat_bottom(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    view = app.grid.pane_views.get(pane.pane_id)
    if view is not None:
        view.scroll_end(animate=False)


async def _h_chat_prev(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    view = app.grid.pane_views.get(pane.pane_id)
    if view is not None:
        view.scroll_to_adjacent_turn(-1, selected_turn_index=pane.selected_turn_index)


async def _h_chat_next(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    view = app.grid.pane_views.get(pane.pane_id)
    if view is not None:
        view.scroll_to_adjacent_turn(1, selected_turn_index=pane.selected_turn_index)


async def _h_theme(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if args:
        if args[0] not in available_theme_names(extra_dirs=app._theme_dirs):
            app.notify_toast(app.lang.t("unknown_theme", theme=args[0]))
            return
        await app.set_theme_name(args[0])
    else:
        app.open_theme_picker()


async def _h_lang(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if args:
        raw = args[0].strip().lower()
        if raw == "auto":
            await app.set_language("auto")
            return
        locales = available_locales(extra_dirs=app._lang_dirs)
        target = args[0]
        if target not in locales:
            normalized = raw.replace("_", "-")
            if normalized in locales:
                target = normalized
            else:
                app.notify_toast(app.lang.t("unknown_lang", locale=args[0]))
                return
        await app.set_language(target)
    else:
        app.open_language_picker()


async def _h_shortcut_edit(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.open_shortcuts_picker()
        return
    action = args[0].lstrip("/").lower()
    if not is_bindable_action(action, COMMAND_BY_NAME):
        app.notify_toast(app.lang.t("shortcut_unknown_action", action=action))
        return
    if len(args) == 1:
        app.open_shortcut_capture(action)
        return
    if args[1].lower() in {"clear", "none"}:
        app.shortcuts.clear(action)
        await app.persist_shortcuts()
        app.notify_toast(app.lang.t("shortcut_cleared_toast", action=action))
        return
    nk = normalize_key(args[1])
    if nk and nk in SYSTEM_LOCKED_KEYS:
        app.notify_toast(app.lang.t("shortcut_reserved_toast", key=nk))
        return
    conflict = app.shortcuts.conflict_for(action, args[1])
    if conflict is not None:
        app.notify_toast(
            app.lang.t("shortcut_conflict_toast", key=nk or args[1], existing=conflict)
        )
        return
    ok, msg = app.shortcuts.assign(action, args[1])
    if not ok:
        app.notify_toast(msg)
        return
    await app.persist_shortcuts()
    app.notify_toast(app.lang.t("shortcut_bound_toast", action=f"/{action}", key=msg))


async def _h_shortcut_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    pane.ephemeral_card = EphemeralCard(
        title=f"{app.lang.t('shortcuts_card_title')} (/shortcut-list)",
        body=format_shortcuts_card(app),
        kind="help",
    )
    app.sync_ui()


async def _h_shortcut_reset(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    app.shortcuts.reset_defaults()
    await app.persist_shortcuts()
    app.sync_ui()
    app.notify_toast(app.lang.t("shortcut_reset_toast"))


async def _h_sync(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    provider_q = parsed.get("wp")
    if parsed.positional:
        target_key = await resolve_account_key(app, parsed.positional[0], provider_q=provider_q)
        if getattr(app, "_last_resolve_ambiguous", False):
            return
        app.run_background_sync_now(account_key=target_key, chat_id=None, notify=True)
        app.notify_toast(app.lang.t("account_syncing", account=target_key))
        return
    accounts = [a for a in await app.completion_cache.get_accounts(app.backend) if a.enabled]
    if provider_q:
        matched = [a for a in accounts if matches_provider_filter(a.key, provider_q, fuzzy=False)]
        if not matched:
            app.notify_toast("No active account to sync.")
            return
        for acc in matched:
            app.run_background_sync_now(account_key=acc.key, chat_id=None, notify=True)
        app.notify_toast(app.lang.t("account_syncing", account=", ".join(a.key for a in matched)))
        return
    if not accounts and not pane.account_key:
        app.notify_toast("No active account to sync.")
        return
    app.run_background_sync_now(account_key=None, chat_id=pane.chat_id, notify=True)
    app.notify_toast("Syncing accounts in background…")


async def _h_chat_sync(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if not pane.chat_id:
        app.notify_toast(app.lang.t("toast_chat_sync_no_chat"))
        return
    if pane.temporary:
        app.notify_toast(app.lang.t("toast_chat_sync_temp"))
        return
    app.run_chat_sync_now(pane.chat_id, notify=True)
    app.notify_toast(app.lang.t("toast_chat_sync_started"))


def _build_upgrade_argv(install_method: str) -> list[str]:
    if install_method == "uv_tool":
        return ["uv", "tool", "upgrade", "siopechat"]
    if install_method == "pipx":
        return ["pipx", "upgrade", "siopechat"]
    return [sys.executable, "-m", "pip", "install", "-U", "siopechat"]


def _format_manual_update_card(info: object, release_url: str) -> str:
    upgrade_cmd = getattr(info, "upgrade_command", None)
    lines = [
        f"- **Current version:** `{getattr(info, 'current_version', __version__)}`",
        f"- **Latest version:** `{getattr(info, 'latest_version', None) or getattr(info, 'current_version', __version__)}`",
        f"- **Install method:** `{getattr(info, 'install_method', 'unknown')}`",
        "- **Status:** Update available (manual upgrade required)",
        f"- **Upgrade command:** `{upgrade_cmd}`"
        if upgrade_cmd
        else f"- **Download:** {release_url}",
    ]
    return "\n".join(lines)


async def _h_update(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if app._update_task is not None and not app._update_task.done():
        app.notify_toast(app.lang.t("update_already_running"))
        return
    app.notify_toast(app.lang.t("update_checking"), ttl=30.0)

    async def _run_update() -> None:
        info = await check_package_update(
            app.backend, "siopechat", current_version=__version__, force=True
        )
        if info.error:
            app.notify_toast(app.lang.t("update_check_failed", error=info.error))
            return
        app.available_update_version = (
            info.latest_version if (info.update_available and info.latest_version) else None
        )
        app.sync_ui()

        if not info.update_available:
            app.notify_toast(app.lang.t("update_up_to_date", version=info.current_version))
            return

        latest = info.latest_version or info.current_version
        if is_msi_install(info.install_method) and sys.platform == "win32":
            app.notify_toast(
                app.lang.t("update_in_progress", version=latest, method="msi"),
                ttl=185.0,
            )
            try:
                await asyncio.to_thread(stage_msi_update_sync, latest)
            except Exception as exc:
                detail = str(exc) or type(exc).__name__
                app.notify_toast(app.lang.t("update_failed", error=detail), ttl=6.0)
                return
            app.available_update_version = None
            app.sync_ui()
            app.notify_toast(app.lang.t("update_success", version=latest), ttl=8.0)
            return

        release_url = info.release_url or "https://github.com/TahsinCr/siopechat/releases/latest"
        if not app.backend.updater.can_self_upgrade(info.install_method):
            app.notify_toast(
                app.lang.t(
                    "update_manual_required",
                    method=info.install_method,
                    command=info.upgrade_command or release_url,
                ),
                ttl=8.0,
            )
            pane.ephemeral_card = EphemeralCard(
                title="SiopeChat Update",
                body=_format_manual_update_card(info, release_url),
                kind="help",
            )
            app.sync_ui()
            return

        argv = _build_upgrade_argv(info.install_method)
        app.notify_toast(
            app.lang.t("update_in_progress", version=latest, method=info.install_method),
            ttl=125.0,
        )
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
            if proc.returncode == 0:
                app.available_update_version = None
                app.sync_ui()
                app.notify_toast(app.lang.t("update_success", version=latest), ttl=8.0)
            else:
                err_msg = stderr.decode("utf-8", errors="replace").strip().splitlines()
                tail = err_msg[-1] if err_msg else f"exit {proc.returncode}"
                app.notify_toast(app.lang.t("update_failed", error=tail), ttl=6.0)
        except Exception as exc:
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
            detail = (
                "timed out after 120s"
                if isinstance(exc, (asyncio.TimeoutError, TimeoutError))
                else (str(exc) or type(exc).__name__)
            )
            app.notify_toast(app.lang.t("update_failed", error=detail), ttl=6.0)

    async def _run_and_clear() -> None:
        try:
            await _run_update()
        finally:
            app._update_task = None

    app._update_task = app._spawn_bg(_run_and_clear())


async def _h_tag_add(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if len(args) < 2:
        app.notify_toast("Usage: /tag-add <name> <value>")
        return
    name = args[0].lstrip("@").strip()
    if not name:
        app.notify_toast("Usage: /tag-add <name> <value>")
        return
    tag = await app.backend.tags.set(name, " ".join(args[1:]))
    app.completion_cache.invalidate("tags")
    app.notify_toast(f"Saved @{tag.name}.")


async def _h_tag_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    custom = await app.completion_cache.get_tags(app.backend)
    lines = [f"- `@{t.name}` → `{t.value}`" for t in custom] or ["(no custom tags)"]
    pane.ephemeral_card = EphemeralCard(title="Custom @ Tags", body="\n".join(lines), kind="help")
    app.sync_ui()


async def _h_tag_remove(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast('Usage: /tag-remove "<name>" ["<name2>" ...]')
        return
    queries = parse_multi_delete_queries(app, cmd, args)
    if not queries:
        return
    existing = await app.completion_cache.get_tags(app.backend)
    existing_map = {t.name.lower(): t.name for t in existing}
    targets: list[str] = []
    seen: set[str] = set()
    not_found: list[str] = []
    for raw_q in queries:
        name = raw_q.lstrip("@").strip()
        if not name:
            continue
        key = name.lower()
        canonical = existing_map.get(key)
        if canonical is None:
            if len(queries) == 1:
                ok = bool(await app.backend.tags.delete(name))
                if ok:
                    app.completion_cache.invalidate("tags")
                    app.notify_toast(app.lang.t("toast_delete_summary", deleted=1))
                else:
                    app.notify_toast(app.lang.t("toast_delete_none_found", items=f"@{name}"))
                return
            not_found.append(f"@{name}")
            continue
        if key not in seen:
            seen.add(key)
            targets.append(canonical)

    async def _delete_one(name: str) -> bool:
        return bool(await app.backend.tags.delete(name))

    async def _on_done(_deleted: int, _failed: list[str]) -> None:
        app.completion_cache.invalidate("tags")

    await confirm_and_run_deletes(
        app,
        targets,
        not_found=not_found,
        ambiguous=False,
        force_confirm=False,
        label_fn=lambda n: f"@{n}",
        delete_one=_delete_one,
        on_done=_on_done,
    )


async def _h_search(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /search <query> [all|chats|messages|projects|artifacts|sources]")
        return
    scope = "all"
    q_words = list(args)
    if len(q_words) >= 2 and q_words[-1].lower() in {
        "all",
        "chats",
        "messages",
        "projects",
        "artifacts",
        "sources",
    }:
        scope = q_words.pop().lower()
    hits = await app.backend.search.query(" ".join(q_words), scope=scope, limit=25)  # type: ignore[arg-type]
    if not hits:
        app.notify_toast("No search matches found.")
        return
    app.open_search_results_picker(" ".join(q_words), hits)


async def _h_version(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if pane.ephemeral_card is not None and pane.ephemeral_card.title == "Versions":
        pane.ephemeral_card = None
        app.sync_ui()
        return

    hello = getattr(app.backend, "server_hello", None) or {}
    st: dict[str, object] = {}
    with contextlib.suppress(Exception):
        status_fn = getattr(app.backend, "status", None)
        if callable(status_fn):
            res = await status_fn()
            if isinstance(res, dict):
                st = res

    backend_ver = st.get("version") or app.backend_version or hello.get("daemon_version") or "?"
    proto_ver = st.get("protocol_version") or hello.get("protocol_version") or "?"
    daemon_state = st.get("state") or app.daemon_state
    pid = st.get("pid") or hello.get("daemon_pid") or "?"
    clients = st.get("active_clients")
    jobs = st.get("active_jobs")
    wp_ver = st.get("webai_provider_version") or hello.get("webai_provider_version")
    wp_line = f"`v{wp_ver}`" if wp_ver else "bundled (rust)"
    caps = st.get("capabilities") or hello.get("capabilities") or []
    caps_str = ", ".join(str(c) for c in caps) if isinstance(caps, (list, tuple)) and caps else "-"

    lines = [
        f"- **SiopeChat:** `v{__version__}`",
        f"- **siopechat-backend:** `v{backend_ver}` (protocol `v{proto_ver}`)",
        f"- **webai-provider:** {wp_line}",
        f"- **Daemon:** `{daemon_state}` · PID `{pid}`"
        + (f" · clients `{clients}` · jobs `{jobs}`" if clients is not None else ""),
        f"- **Capabilities:** {caps_str}",
        f"- **Python:** `{sys.version.split()[0]}` ({platform.system()} {platform.machine()})",
        f"- **Config:** `{app.backend.paths.config_dir}`",
        f"- **Data:** `{app.backend.paths.data_dir}`",
    ]
    pane.ephemeral_card = EphemeralCard(title="Versions", body="\n".join(lines), kind="help")
    app.sync_ui()


SYSTEM_HANDLERS = {
    "help": _h_help,
    "news": _h_news,
    "version": _h_version,
    "quit": _h_quit,
    "panel-split": _h_split,
    "panel-split-h": _h_split,
    "panel-split-v": _h_split,
    "panel-move": _h_panel_move,
    "pane-close": _h_pane_close,
    "pane-focus": _h_pane_focus,
    "sidebar": _h_sidebar,
    "thinking": _h_thinking,
    "collapse-prompts": _h_collapse_prompts,
    "chat-top": _h_chat_top,
    "chat-bottom": _h_chat_bottom,
    "chat-prev": _h_chat_prev,
    "chat-next": _h_chat_next,
    "theme": _h_theme,
    "lang": _h_lang,
    "date-time": _h_date_time,
    "shortcut": _h_shortcut_list,
    "shortcut-list": _h_shortcut_list,
    "shortcut-edit": _h_shortcut_edit,
    "shortcut-reset": _h_shortcut_reset,
    "sync": _h_sync,
    "chat-sync": _h_chat_sync,
    "update": _h_update,
    "tag": _h_tag_list,
    "tag-list": _h_tag_list,
    "tag-add": _h_tag_add,
    "tag-remove": _h_tag_remove,
    "search": _h_search,
}
