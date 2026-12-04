"""Clean command handler dispatch table, /help cards, turn actions, and URL confirm."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
import webbrowser
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import orjson
from siopechat_backend import DuplicateSessionError, MessageRecord, PartRecord

from .. import __version__
from ..markdown import format_preview_card_body
from ..shortcuts import (
    EFFORT_NAV_ACTIONS,
    LOCKED_KEY_DESCRIPTIONS,
    PANE_NAV_ACTIONS,
    SYSTEM_LOCKED_KEYS,
    is_bindable_action,
    normalize_key,
)
from ..state import EphemeralCard, PaneState
from ..theme import THEMES
from ..widgets.picker import PickerModel, PickerOption
from .completer import eligible_models_for_pane
from .registry import COMMAND_BY_NAME, parent_commands, split_command_args

if TYPE_CHECKING:
    from ..app import SiopeApp

CommandHandler = Callable[["SiopeApp", PaneState, str, list[str]], Awaitable[None]]

_PROVIDERS: tuple[str, ...] = ("chatgpt", "gemini", "claude", "grok")


# ---------------------------------------------------------------------------
# /help formatting & URL confirmation
# ---------------------------------------------------------------------------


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


async def confirm_and_open_url(app: SiopeApp, url: str) -> None:
    """Open inline non-selectable question + Yes/No rows before opening external URL."""
    app.picker.show_model(
        PickerModel(
            mode="confirm",
            title="External Link",
            question=app.lang.t("confirm_open_url", url=url),
            items=[
                PickerOption(id="yes", label=app.lang.t("confirm_yes"), kind="yes", payload=url),
                PickerOption(id="no", label=app.lang.t("confirm_no"), kind="no", payload=None),
            ],
            on_accept=lambda opt: _finish_open_url(app, opt),
        )
    )


def _finish_open_url(app: SiopeApp, opt: PickerOption) -> None:
    app.picker.show_model(None)
    if opt.kind == "yes" and opt.payload:
        if os.environ.get("SIOPECHAT_NO_BROWSER") != "1":
            webbrowser.open(str(opt.payload))
        app.notify_toast(f"Opened {opt.payload}")


# ---------------------------------------------------------------------------
# Entry point & shared resolution helpers
# ---------------------------------------------------------------------------


async def execute_command(app: SiopeApp, raw_line: str) -> None:
    """Parse and run a slash command safely, surfacing any backend error as a toast."""
    try:
        tokens = split_command_args(raw_line.lstrip("/"))
    except ValueError as exc:
        app.notify_toast(f"Command parse error: {exc}")
        return
    if not tokens:
        return
    cmd = tokens[0].lower()
    handler = HANDLERS.get(cmd)
    if handler is None:
        app.notify_toast(f"Unknown or incomplete command: /{cmd}")
        return
    try:
        await handler(app, app.workspace.focused, cmd, tokens[1:])
    except Exception as exc:
        app.notify_toast(f"Error: {exc}")


async def _bind_pane_to_account(app: SiopeApp, pane: PaneState, info: Any) -> None:
    pane.account_key = info.key
    pane.provider = info.provider
    pane.model = info.default_model
    pane.effort = info.default_effort
    if pane.model is None and info.enabled:
        models = await app.completion_cache.get_models(app.backend, info.key, prefer_cache=False)
        if models:
            pane.model = models[0].id
            pane.effort = models[0].default_effort


async def _resolve_account_key(app: SiopeApp, token: str) -> str:
    accounts = await app.completion_cache.get_accounts(app.backend)
    for a in accounts:
        if a.key == token or a.label.lower() == token.lower():
            return a.key
    return token


async def _resolve_project(
    app: SiopeApp, account_key: str | None, token: str, *, all_accounts: bool = False
) -> Any | None:
    if all_accounts:
        projects = await app.completion_cache.get_all_projects(
            app.backend, prefer_account=account_key
        )
    elif account_key:
        projects = await app.completion_cache.get_projects(app.backend, account_key)
    else:
        return None
    for p in projects:
        if p.id == token or p.name.lower() == token.lower():
            return p
    return None


def _find_artifact(messages: list[Any], name: str) -> Any:
    for msg in reversed(messages):
        for art in msg.artifacts:
            if art.name == name or art.id == name:
                return art
    return None


async def _after_account_added(app: SiopeApp, pane: PaneState, info: Any) -> None:
    app.completion_cache.invalidate("accounts", "models")
    await app._refresh_accounts_cache()
    pane.account_key = info.key
    pane.provider = info.provider
    models = await app.completion_cache.get_models(app.backend, info.key, prefer_cache=False)
    if models:
        pane.model = models[0].id
        pane.effort = models[0].default_effort
    app.notify_toast(f"Added account {info.key}.")
    app.sync_ui()


# ---------------------------------------------------------------------------
# General / UI / Workspace handlers
# ---------------------------------------------------------------------------


async def _h_help(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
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


async def _h_quit(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.action_quit()


async def _h_split(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    direction = "v" if (cmd == "split-v" or (args and args[0].lower().startswith("v"))) else "h"
    await app.split_focused(direction)


async def _h_pane_close(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.close_focused_pane()


async def _h_pane_focus(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /pane-focus <1..9>")
        return
    try:
        idx = int(args[0])
    except ValueError:
        app.notify_toast("Usage: /pane-focus <1..9>")
        return
    if app.workspace.focus_index(idx):
        app.sync_ui()
    else:
        app.notify_toast(f"Pane #{idx} does not exist.")


async def _h_sidebar(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.action_toggle_sidebar()


async def _h_thinking(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.action_toggle_thinking()


async def _h_details(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.action_toggle_details()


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


async def _h_settings(app: SiopeApp, _pane: PaneState, cmd: str, _args: list[str]) -> None:
    app.open_settings_picker(general_only=(cmd == "general"))


async def _h_theme(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if args:
        if args[0] not in THEMES:
            app.notify_toast(f"Unknown theme: {args[0]}")
            return
        await app.set_theme_name(args[0])
    else:
        app.open_theme_picker()


async def _h_lang(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if args and args[0] in {"en", "tr", "ru"}:
        await app.set_language(args[0])
    else:
        app.open_language_picker()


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


async def _h_sync(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if not pane.account_key:
        app.notify_toast("No active account to sync.")
        return
    app.run_background_sync_now(account_key=pane.account_key, chat_id=pane.chat_id, notify=True)
    app.notify_toast("Syncing account in background…")


async def _h_chat_sync(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if not pane.chat_id:
        app.notify_toast("No active chat to sync.")
        return
    if pane.temporary:
        app.notify_toast("Temporary chats cannot be synced.")
        return
    app.run_chat_sync_now(pane.chat_id, notify=True)
    app.notify_toast("Syncing active chat in background…")


async def _h_update(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    apply_now = bool(args and args[0].strip().lower() == "apply")
    info = await app.backend.updater.check_update("siopechat", current_version=__version__)
    if info.error:
        app.notify_toast(f"Update check failed: {info.error}")
        return

    release_url = info.release_url or "https://github.com/TahsinCr/siopechat/releases/latest"
    can_auto = app.backend.updater.can_self_upgrade(info.install_method)

    if apply_now:
        if not info.update_available:
            app.notify_toast(f"Already up to date (v{info.current_version}).")
            return
        if not can_auto:
            app.notify_toast(
                f"Auto-upgrade disabled for {info.install_method}: "
                f"{info.upgrade_command or release_url}"
            )
            return
        argv: list[str]
        if info.install_method == "uv_tool":
            argv = ["uv", "tool", "upgrade", "siopechat"]
        elif info.install_method == "pipx":
            argv = ["pipx", "upgrade", "siopechat"]
        else:
            argv = [sys.executable, "-m", "pip", "install", "-U", "siopechat"]
        app.notify_toast(f"Upgrading siopechat via {info.install_method}…")
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
            if proc.returncode == 0:
                app.notify_toast(f"Upgraded to v{info.latest_version}. Restart siopechat to apply.")
            else:
                err_msg = stderr.decode("utf-8", errors="replace").strip().splitlines()
                tail = err_msg[-1] if err_msg else f"exit {proc.returncode}"
                app.notify_toast(f"Upgrade failed: {tail}")
        except Exception as exc:
            app.notify_toast(f"Upgrade failed: {exc}")
        return

    lines = [
        f"- **Current version:** `{info.current_version}`",
        f"- **Latest version:** `{info.latest_version or info.current_version}`",
        f"- **Install method:** `{info.install_method}`",
    ]
    if info.update_available:
        lines.append("- **Status:** Update available")
        if info.upgrade_command:
            lines.append(f"- **Upgrade command:** `{info.upgrade_command}`")
        else:
            lines.append(f"- **Download:** {release_url}")
        if can_auto:
            lines.append(
                "\nRun `/update apply` to upgrade automatically, then restart `siopechat`."
            )
    else:
        lines.append("- **Status:** Up to date")
    pane.ephemeral_card = EphemeralCard(
        title="SiopeChat Update",
        body="\n".join(lines),
        kind="help",
    )
    app.sync_ui()


# ---------------------------------------------------------------------------
# Account & auth handlers
# ---------------------------------------------------------------------------


async def _h_account(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    await app.open_account_picker()


async def _h_account_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    accounts = await app.completion_cache.get_accounts(app.backend)
    if not accounts:
        pane.ephemeral_card = EphemeralCard(
            title="Accounts", body="(no configured accounts)", kind="list"
        )
    else:
        lines = [
            f"- `{a.key}` ({a.provider}) · {'enabled' if a.enabled else 'disabled'} · {'auth ok' if a.authenticated else a.session_state}"
            for a in accounts
        ]
        pane.ephemeral_card = EphemeralCard(title="Accounts", body="\n".join(lines), kind="help")
    app.sync_ui()


async def _h_account_add(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if len(args) < 2:
        app.notify_toast("Usage: /account-add <name> <provider> [browser]")
        return
    name, prov_name = args[0], args[1]
    browser = args[2] if len(args) >= 3 else None
    try:
        info = await app.backend.accounts.add_from_browser(prov_name, label=name, browser=browser)
    except DuplicateSessionError as dup:
        app.notify_toast(app.lang.t("toast_duplicate_session", existing=dup.existing_account_key))
        return
    except Exception as exc:
        app.notify_toast(f"Account add failed: {exc}")
        return
    await _after_account_added(app, pane, info)


async def _h_account_cookies(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if len(args) < 3:
        app.notify_toast("Usage: /account-cookies <name> <provider> <cookies_path>")
        return
    name, prov_name, path_arg = args[0], args[1], " ".join(args[2:])
    cookie_path = Path(path_arg).expanduser()
    try:
        info = await app.backend.accounts.add_from_cookies(prov_name, cookie_path, label=name)
    except DuplicateSessionError as dup:
        app.notify_toast(app.lang.t("toast_duplicate_session", existing=dup.existing_account_key))
        return
    except Exception as exc:
        app.notify_toast(f"Cookie import failed: {exc}")
        return
    await _after_account_added(app, pane, info)


async def _h_account_update(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-update <account> [browser]")
        return
    target_key = await _resolve_account_key(app, args[0])
    browser = args[1] if len(args) >= 2 else None
    try:
        updated = await app.backend.accounts.update_credentials(target_key, browser=browser)
        app.completion_cache.invalidate("accounts")
        await app._refresh_accounts_cache()
        app.notify_toast(f"Updated session for {updated.key}.")
    except DuplicateSessionError as dup:
        app.notify_toast(app.lang.t("toast_duplicate_session", existing=dup.existing_account_key))
    except Exception as exc:
        app.notify_toast(f"Update failed: {exc}")


async def _h_account_toggle(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast(f"Usage: /{cmd} <account>")
        return
    target_key = await _resolve_account_key(app, args[0])
    enabled = cmd == "account-enable"
    await app.backend.accounts.set_enabled(target_key, enabled)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(f"{'Enabled' if enabled else 'Disabled'} {target_key}.")


async def _h_account_remove(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-remove <account>")
        return
    target_key = await _resolve_account_key(app, args[0])
    await app.backend.accounts.remove(target_key)
    app.completion_cache.invalidate("all")
    await app._refresh_accounts_cache()
    remaining = await app.completion_cache.get_accounts(app.backend)
    fallback = remaining[0] if remaining else None
    for p_state in app.workspace.panes.values():
        if p_state.account_key == target_key:
            p_state.chat_id = None
            p_state.chat_title = ""
            p_state.messages.clear()
            p_state.selected_turn_index = None
            p_state.account_key = fallback.key if fallback else None
            p_state.provider = fallback.provider if fallback else ""
            p_state.model = fallback.default_model if fallback else None
            p_state.effort = fallback.default_effort if fallback else None
    app.notify_toast(f"Removed {target_key}.")
    app.sync_ui()


async def _h_account_auth(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-auth <account>")
        return
    target_key = await _resolve_account_key(app, args[0])
    status_acc = await app.backend.accounts.authenticate(target_key)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(f"Auth status for {status_acc.key}: {status_acc.session_state}")


async def _h_account_logout(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-logout <account>")
        return
    target_key = await _resolve_account_key(app, args[0])
    updated = await app.backend.accounts.forget_session(target_key)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(f"Cleared session for {updated.key} ({updated.session_state}).")
    app.sync_ui()


async def _h_account_status(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    raw_target = args[0] if args else pane.account_key
    if not raw_target:
        app.notify_toast("No active account selected.")
        return
    target_key = await _resolve_account_key(app, raw_target)
    info = await app.backend.accounts.session_status(target_key)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(
        f"{info.key}: {info.session_state} ({'enabled' if info.enabled else 'disabled'})"
    )


async def _h_account_sync(app: SiopeApp, _pane: PaneState, _cmd: str, _args: list[str]) -> None:
    accounts = await app.completion_cache.get_accounts(app.backend)
    enabled_accs = [a for a in accounts if a.enabled]
    if not enabled_accs:
        app.notify_toast("No enabled accounts to sync.")
        return
    app.run_background_sync_now(account_key=None, notify=True)
    app.notify_toast(f"Syncing {len(enabled_accs)} account(s) in background…")


async def _h_auth(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    existing = await app.backend.accounts.list()
    by_provider: dict[str, list[Any]] = {}
    for acc in existing:
        by_provider.setdefault(acc.provider, []).append(acc)

    def _target_for_provider(prov: str) -> Any | None:
        accs = by_provider.get(prov, [])
        if not accs:
            return None
        default_key = f"{prov}:{prov}"
        return next((a for a in accs if a.key == default_key), accs[0])

    async def _upsert_provider(prov: str) -> tuple[str, Any] | None:
        target = _target_for_provider(prov)
        if target is not None:
            updated = await app.backend.accounts.update_credentials(target.key)
            return ("updated", updated)
        info = await app.backend.accounts.add_from_browser(prov, label=prov)
        if not info.authenticated:
            with contextlib.suppress(Exception):
                await app.backend.accounts.remove(info.key)
            return None
        return ("added", info)

    if args:
        prov_arg = args[0].strip().lower()
        if prov_arg not in _PROVIDERS:
            app.notify_toast(
                f"Unknown provider: {prov_arg}. Choose chatgpt, gemini, claude, or grok."
            )
            return
        try:
            res = await _upsert_provider(prov_arg)
        except DuplicateSessionError as dup:
            app.notify_toast(
                app.lang.t("toast_duplicate_session", existing=dup.existing_account_key)
            )
            return
        except Exception as exc:
            app.notify_toast(f"Auth failed for {prov_arg}: {exc}")
            return
        if res is None:
            app.notify_toast(f"No authenticated {prov_arg} session found in browser.")
            return
        kind, info = res
        app.completion_cache.invalidate("accounts", "models")
        await app._refresh_accounts_cache()
        if not pane.account_key:
            await _bind_pane_to_account(app, pane, info)
        verb = "Updated" if kind == "updated" else "Authenticated and added"
        app.notify_toast(f"{verb} {info.key}.")
        app.sync_ui()
        return

    added_keys: list[str] = []
    updated_keys: list[str] = []
    first_added: Any = None
    for prov in _PROVIDERS:
        try:
            res = await _upsert_provider(prov)
        except Exception:
            continue
        if res is None:
            continue
        kind, info = res
        if kind == "updated":
            updated_keys.append(info.key)
        else:
            added_keys.append(info.key)
            if first_added is None:
                first_added = info

    if not added_keys and not updated_keys:
        app.notify_toast("No authenticated browser sessions found.")
        return
    app.completion_cache.invalidate("accounts", "models")
    await app._refresh_accounts_cache()
    if not pane.account_key and first_added is not None:
        await _bind_pane_to_account(app, pane, first_added)
    parts: list[str] = []
    if added_keys:
        parts.append(f"added: {', '.join(added_keys)}")
    if updated_keys:
        parts.append(f"updated: {', '.join(updated_keys)}")
    app.notify_toast("Auth " + " · ".join(parts))
    app.sync_ui()


# ---------------------------------------------------------------------------
# Model, effort, tool & research handlers
# ---------------------------------------------------------------------------


async def _h_model(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        await app.open_model_picker()
        return
    pairs = await eligible_models_for_pane(app, pane)
    if not pairs:
        app.notify_toast("Add or enable an account first (/auth or /account-add).")
        return
    q_model = args[0].strip().lower()
    q_effort = args[1].strip().lower() if len(args) >= 2 else None
    matched = next(
        (
            (a, m)
            for a, m in pairs
            if a.key == pane.account_key and (m.id.lower() == q_model or m.title.lower() == q_model)
        ),
        None,
    ) or next(
        ((a, m) for a, m in pairs if m.id.lower() == q_model or m.title.lower() == q_model),
        None,
    )
    if matched is None:
        app.notify_toast(f"Model not found: {args[0]}")
        return
    acc, target_m = matched
    chosen_effort = target_m.default_effort
    if q_effort is not None:
        if target_m.efforts:
            eff_match = next(
                (
                    e.id
                    for e in target_m.efforts
                    if e.id.lower() == q_effort or e.name.lower() == q_effort
                ),
                None,
            )
            if eff_match is None:
                app.notify_toast(f"Invalid effort '{args[1]}' for {target_m.id}.")
                return
            chosen_effort = eff_match
        else:
            chosen_effort = args[1]
    if pane.account_key != acc.key:
        if pane.chat_id and not pane.messages:
            pane.chat_id = None
            pane.chat_title = ""
        pane.account_key = acc.key
        pane.provider = acc.provider
    pane.model = target_m.id
    pane.effort = chosen_effort
    await app.backend.accounts.set_preferences(
        acc.key, default_model=target_m.id, default_effort=chosen_effort
    )
    app.sync_ui()


async def _h_effort(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key:
        app.notify_toast("Add or select an account first.")
        return
    if args:
        pane.effort = args[0]
        await app.backend.accounts.set_preferences(pane.account_key, default_effort=pane.effort)
        app.sync_ui()
    else:
        await app.open_effort_picker()


async def _h_tool(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        cur = pane.active_tool or "none"
        app.notify_toast(f"Active tool: {cur} (options: none, web, research, image)")
        return
    choice = args[0].strip().lower()
    if choice in {"none", "off", "clear"}:
        pane.active_tool = None
        app.notify_toast("Cleared prompt tool.")
    elif choice in {"web", "research", "image"}:
        pane.active_tool = choice
        app.notify_toast(f"Active tool set to: {choice}")
    else:
        app.notify_toast(f"Unknown tool: {choice}. Choose none, web, research, or image.")


async def _h_research(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /research <start|pause|cancel|wait>")
        return
    if not pane.chat_id:
        app.notify_toast("No active chat for research.")
        return
    sub = args[0].strip().lower()
    turns = pane.turns()
    ai_msg = None
    if pane.selected_turn_index is not None and 0 <= pane.selected_turn_index < len(turns):
        ais = turns[pane.selected_turn_index][1]
        ai_msg = ais[-1] if ais else None
    if ai_msg is None:
        ai_msg = next(
            (
                m
                for m in reversed(pane.messages)
                if m.role == "assistant" and m.research is not None
            ),
            next((m for m in reversed(pane.messages) if m.role == "assistant"), None),
        )
    if ai_msg is None:
        app.notify_toast("No assistant response found for research.")
        return
    actions = {
        "start": app.backend.messages.start_research,
        "pause": app.backend.messages.pause_research,
        "cancel": app.backend.messages.cancel_research,
        "wait": app.backend.messages.wait_research,
    }
    fn = actions.get(sub)
    if fn is None:
        app.notify_toast("Usage: /research <start|pause|cancel|wait>")
        return
    rec = await fn(pane.chat_id, ai_msg.id)
    state_label = rec.state if rec is not None else "done"
    app.notify_toast(f"Research {sub}: {state_label}")


# ---------------------------------------------------------------------------
# Attachments, artifacts & downloads handlers
# ---------------------------------------------------------------------------


async def _h_attach(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /attach <path>")
        return
    p = Path(" ".join(args)).expanduser()
    if not p.exists() or not p.is_file():
        app.notify_toast(f"File not found: {p}")
        return
    pane.pending_attachments.append(p.resolve())
    app.notify_toast(f"Attached {p.name}.")
    app.sync_ui()


async def _h_attach_remove(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /attach-remove <name>")
        return
    target = args[0]
    before_len = len(pane.pending_attachments)
    pane.pending_attachments = [p for p in pane.pending_attachments if p.name != target]
    app.notify_toast(
        f"Removed {target}."
        if len(pane.pending_attachments) < before_len
        else f"Not pending: {target}"
    )
    app.sync_ui()


async def _h_attach_clear(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    pane.pending_attachments.clear()
    app.notify_toast("Cleared pending attachments.")
    app.sync_ui()


async def _h_attach_download(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args or not pane.chat_id:
        app.notify_toast("Usage: /attach-download <name> inside an open chat.")
        return
    dl = await app.backend.downloads.download_user_attachment(pane.chat_id, " ".join(args))
    app.completion_cache.invalidate("downloads")
    app.notify_toast(app.lang.t("toast_saved", what=dl.name))


async def _h_artifact_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    seen: list[str] = []
    seen_names: set[str] = set()
    for msg in reversed(pane.messages):
        for art in msg.artifacts:
            if art.name not in seen_names:
                seen_names.add(art.name)
                seen.append(f"- `{art.name}` ({art.mime_type})")
    body = "\n".join(seen) or "(no artifacts in current chat)"
    pane.ephemeral_card = EphemeralCard(title="Artifacts", body=body, kind="help")
    app.sync_ui()


async def _h_artifact_open_or_dl(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args or not pane.chat_id:
        app.notify_toast(f"Usage: /{cmd} <filename>")
        return
    art_name = " ".join(args)
    art = _find_artifact(pane.messages, art_name)
    if art is None:
        app.notify_toast(f"Artifact not found: {art_name}")
        return
    if cmd == "artifact-download":
        dl = await app.backend.downloads.download_artifact(pane.chat_id, art)
        app.completion_cache.invalidate("downloads")
        app.notify_toast(app.lang.t("toast_saved", what=dl.name))
        return
    if not art.local_path:
        dl = await app.backend.downloads.download_artifact(pane.chat_id, art)
        app.completion_cache.invalidate("downloads")
        preview = await app.backend.downloads.read_preview(dl.path)
    else:
        preview = await app.backend.downloads.read_preview(art)
    title, body, lang_name = format_preview_card_body(preview)
    pane.ephemeral_card = EphemeralCard(title=title, body=body, kind="preview", language=lang_name)
    app.sync_ui()


async def _h_artifact_close(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    pane.ephemeral_card = None
    app.sync_ui()
    app.schedule_precreate_chat(pane)


async def _h_downloads(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    dls = await app.completion_cache.get_downloads(app.backend)
    if not dls:
        pane.ephemeral_card = EphemeralCard(
            title="Downloads", body="(no downloads yet)", kind="list"
        )
    else:
        lines = [f"- `{d.name}` (`{d.id}` · {d.size_bytes} B) — `{d.path}`" for d in dls]
        pane.ephemeral_card = EphemeralCard(title="Downloads", body="\n".join(lines), kind="help")
    app.sync_ui()


async def _h_download_remove(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /download-remove <id>")
        return
    await app.backend.downloads.remove_download(args[0], delete_file=True)
    app.completion_cache.invalidate("downloads")
    app.notify_toast(f"Removed download {args[0]}.")


# ---------------------------------------------------------------------------
# Chat & history handlers
# ---------------------------------------------------------------------------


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
    if old_chat_id and not app.streams.is_streaming(old_chat_id):
        app._spawn_bg(app.backend.chats.evict(old_chat_id))
    if pane.loading_task is not None and not pane.loading_task.done():
        pane.loading_task.cancel()
    pane.loading_task = None
    pane.loading_source = None
    pane.chat_id = None
    pane.chat_title = " ".join(args) if args else ""
    pane.temporary = is_temp
    if is_temp:
        pane.project_id = None
        pane.project_name = None
    pane.messages.clear()
    pane.has_older = False
    pane.oldest_ordinal = None
    pane.selected_turn_index = None
    pane.pending_action = None
    pane.pending_action_arg = ""
    pane.ephemeral_card = None
    app.sync_ui()
    app.schedule_precreate_chat(pane)


async def _h_chat_close(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if pane.pending_create_task is not None and not pane.pending_create_task.done():
        pane.pending_create_task.cancel()
    pane.pending_create_task = None
    if pane.loading_task is not None and not pane.loading_task.done():
        pane.loading_task.cancel()
    pane.loading_task = None
    pane.loading_source = None
    if pane.chat_id and not app.streams.is_streaming(pane.chat_id):
        await app.backend.chats.evict(pane.chat_id)
    pane.chat_id = None
    pane.chat_title = ""
    pane.temporary = False
    pane.project_id = None
    pane.project_name = None
    pane.messages.clear()
    pane.has_older = False
    pane.oldest_ordinal = None
    pane.selected_turn_index = None
    pane.pending_action = None
    pane.pending_action_arg = ""
    pane.ephemeral_card = None
    app.sync_ui()


async def _h_chat_older(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if not pane.chat_id or not pane.has_older or pane.oldest_ordinal is None:
        app.notify_toast("No older messages to load.")
        return
    win = await app.backend.chats.open(
        pane.chat_id, before_ordinal=pane.oldest_ordinal, auto_prepare=False
    )
    existing_ids = {m.id for m in pane.messages}
    prepended = [m for m in win.messages if m.id not in existing_ids]
    if prepended:
        pane.messages = prepended + pane.messages
    pane.has_older = win.has_older
    pane.oldest_ordinal = win.oldest_ordinal
    app.notify_toast(f"Loaded {len(prepended)} older message(s).")
    app.sync_ui()


async def _h_chat_open(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /chat-open <chat_title_or_id>")
        return
    query_name = " ".join(args)
    chats = await app.completion_cache.get_all_chats(
        app.backend, limit_per_account=5000, prefer_account=pane.account_key
    )
    match = next(
        (c for c in chats if c.id == query_name or c.title.lower() == query_name.lower()),
        None,
    )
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
    if pane.account_key:
        page = await app.backend.chats.list(pane.account_key, limit=5000, sync=False)
        app.completion_cache.set_chats(pane.account_key, page.items)
    app.notify_toast(f"Renamed chat to {updated.title}.")
    app.sync_ui()


async def _h_chat_delete(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    if not pane.chat_id:
        app.notify_toast("No open chat to delete.")
        return
    acc_key = pane.account_key
    await app.backend.chats.delete(pane.chat_id)
    pane.chat_id = None
    pane.chat_title = ""
    pane.messages.clear()
    pane.has_older = False
    pane.oldest_ordinal = None
    pane.selected_turn_index = None
    if acc_key:
        page = await app.backend.chats.list(acc_key, limit=5000, sync=False)
        app.completion_cache.set_chats(acc_key, page.items)
    app.notify_toast("Deleted chat.")
    app.sync_ui()


async def _h_chat_move(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.chat_id or not pane.account_key or not args:
        app.notify_toast("Usage: /chat-move <project> inside an open chat.")
        return
    proj = await _resolve_project(app, pane.account_key, " ".join(args))
    if proj is None:
        app.notify_toast(f"Project not found: {' '.join(args)}")
        return
    updated = await app.backend.chats.move_to_project(pane.chat_id, proj.id)
    pane.apply_summary(updated, project_name=proj.name)
    page = await app.backend.chats.list(pane.account_key, limit=5000, sync=False)
    app.completion_cache.set_chats(pane.account_key, page.items)
    app.notify_toast(f"Moved chat to {proj.name}.")
    app.sync_ui()


async def _h_chat_download(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.chat_id:
        app.notify_toast("No open chat to download.")
        return
    raw_fmt = args[0].strip().lower() if args else "json"
    fmt = "markdown" if raw_fmt in {"md", "markdown"} else "json"
    path = await app.backend.downloads.export_chat(pane.chat_id, fmt)
    app.completion_cache.invalidate("downloads")
    app.notify_toast(app.lang.t("toast_saved", what=path.name))


async def _h_copy_chat(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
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


# ---------------------------------------------------------------------------
# Turn selection & turn-targeted actions
# ---------------------------------------------------------------------------


async def _h_select(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    turns = pane.turns()
    if not turns:
        app.notify_toast("No turns to select.")
        return
    if args:
        try:
            idx = int(args[0])
        except ValueError:
            app.notify_toast("Usage: /select <index>")
            return
        if not (0 <= idx < len(turns)):
            app.notify_toast(f"Turn index out of range (0..{len(turns) - 1}).")
            return
        pane.selected_turn_index = idx
    else:
        pane.selected_turn_index = None if pane.selected_turn_index is not None else len(turns) - 1
    app.sync_ui()


async def _h_turn_action(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    turns = pane.turns()
    if not turns:
        app.notify_toast("No turns available.")
        return
    arg_text = " ".join(args)
    if pane.selected_turn_index is None:
        pane.selected_turn_index = len(turns) - 1
        pane.pending_action = cmd
        pane.pending_action_arg = arg_text
        app.sync_ui()
        return
    await apply_turn_action(app, cmd, arg_text)


def trim_pane_messages_for_turn(
    pane: PaneState,
    turn_idx: int,
    *,
    keep_user_msg: bool,
    keep_ai_msgs: bool = False,
) -> int:
    """Drop turns after `turn_idx` (and optionally its user/AI messages) before edit/retry/branch."""
    turns = pane.turns()
    kept: list[MessageRecord] = []
    for t_i, (u_m, a_ms) in enumerate(turns):
        if t_i < turn_idx:
            if u_m is not None:
                kept.append(u_m)
            kept.extend(a_ms)
        elif t_i == turn_idx:
            if keep_user_msg and u_m is not None:
                kept.append(u_m)
            if keep_ai_msgs:
                kept.extend(a_ms)
    pane.messages = kept
    return (kept[-1].ordinal + 1) if kept else 0


async def apply_turn_action(app: SiopeApp, cmd: str, arg_text: str = "") -> None:
    """Execute a turn-targeted command (`/copy*`, `/edit`, `/retry`, `/branch`) on selected turn."""
    pane = app.workspace.focused
    turns = pane.turns()
    idx = pane.selected_turn_index
    if idx is None or not (0 <= idx < len(turns)):
        return
    user_msg, ai_msgs = turns[idx]
    ai_msg = ai_msgs[-1] if ai_msgs else None

    if cmd in {"copy", "copy-response"}:
        if ai_msg and ai_msg.text:
            app.copy_to_clipboard(ai_msg.text)
            app.notify_toast(app.lang.t("toast_copied", what="response"))
        return
    if cmd == "copy-message":
        if user_msg and user_msg.text:
            app.copy_to_clipboard(user_msg.text)
            app.notify_toast(app.lang.t("toast_copied", what="message"))
        return
    if cmd == "copy-think":
        if ai_msg:
            think = "\n".join(p.text for p in ai_msg.parts if p.kind == "thinking" and p.text)
            if think:
                app.copy_to_clipboard(think)
                app.notify_toast(app.lang.t("toast_copied", what="thinking"))
                return
        app.notify_toast("No thinking trace on selected turn.")
        return
    if not pane.chat_id:
        return
    if cmd in {"branch", "branch-split"}:
        if ai_msg is None:
            app.notify_toast("Selected turn has no completed response yet.")
            return
        old_chat_id = pane.chat_id
        old_messages = list(pane.messages)
        old_selected = pane.selected_turn_index
        trim_pane_messages_for_turn(pane, idx, keep_user_msg=True, keep_ai_msgs=True)
        kept_messages = list(pane.messages)
        if cmd == "branch-split":
            pane.messages = old_messages
            pane.selected_turn_index = None
            pane.editing_ai_msg_id = None
            pane.editing_turn_index = None
            await app.split_focused("h")
            target_pane = app.workspace.focused
            if target_pane is pane:
                return
            target_pane.project_id = pane.project_id
            target_pane.project_name = pane.project_name
            restore_msgs: list[MessageRecord] = []
        else:
            pane.messages = old_messages
            target_pane = pane
            restore_msgs = old_messages
        if target_pane.loading_task is not None and not target_pane.loading_task.done():
            target_pane.loading_task.cancel()
        target_pane.selected_turn_index = None
        target_pane.editing_ai_msg_id = None
        target_pane.editing_turn_index = None
        target_pane.ephemeral_card = None
        target_pane.messages = []
        target_pane.loading_source = "branch"
        app.sync_ui()

        async def _branch_pipeline() -> None:
            try:
                await asyncio.sleep(0)
                if (
                    target_pane.pane_id not in app.workspace.panes
                    or target_pane.loading_source != "branch"
                ):
                    return
                new_summary = await app.backend.chats.branch(
                    old_chat_id, ai_msg.id, title=arg_text or None
                )
            except asyncio.CancelledError:
                return
            except Exception as exc:
                if (
                    target_pane.pane_id in app.workspace.panes
                    and target_pane.loading_source == "branch"
                ):
                    target_pane.messages = restore_msgs
                    target_pane.selected_turn_index = old_selected if target_pane is pane else None
                    target_pane.loading_source = None
                    app.sync_ui()
                    app.notify_toast(f"Error: {exc}")
                return
            if (
                target_pane.pane_id not in app.workspace.panes
                or target_pane.loading_source != "branch"
            ):
                return
            target_pane.apply_summary(new_summary, project_name=target_pane.project_name)
            target_pane.loading_source = None
            target_pane.messages = [replace(m, chat_id=new_summary.id) for m in kept_messages]
            if target_pane.account_key:
                page = await app.backend.chats.list(target_pane.account_key, limit=5000, sync=False)
                app.completion_cache.set_chats(target_pane.account_key, page.items)
            app.sync_ui()
            app.notify_toast(app.lang.t("toast_branched", title=new_summary.title))

        target_pane.loading_task = app._spawn_bg(_branch_pipeline())
        return
    if cmd == "retry" and (ai_msg is not None or user_msg is not None):
        pane.selected_turn_index = None
        if pane.streaming:
            await app.cancel_active_stream(pane)
        trim_pane_messages_for_turn(pane, idx, keep_user_msg=True)
        if ai_msg is not None:
            app.start_turn_stream(
                pane,
                lambda: app.backend.messages.retry(
                    pane.chat_id or "",
                    ai_msg.id,
                    model=pane.model,
                    effort=pane.effort,
                ),
            )
        elif user_msg is not None:
            app.start_turn_stream(
                pane,
                lambda: app.backend.messages.send(
                    pane.chat_id or "",
                    user_msg.text,
                    model=pane.model,
                    effort=pane.effort,
                ),
            )
        return
    if cmd == "edit" and (ai_msg is not None or user_msg is not None):
        new_prompt = arg_text.strip()
        if not new_prompt:
            if ai_msg is not None:
                pane.editing_ai_msg_id = ai_msg.id
            pane.editing_turn_index = idx
            pane.selected_turn_index = None
            pane.pending_action = None
            pane.pending_action_arg = ""
            prompt_txt = user_msg.text if user_msg else ""
            app.composer.load_text(prompt_txt)
            app.composer.set_cursor_from_offset(len(prompt_txt))
            app.composer.focus()
            app.sync_ui()
            app.notify_toast(app.lang.t("toast_edit_mode", index=idx))
            return
        pane.selected_turn_index = None
        if pane.streaming:
            await app.cancel_active_stream(pane)
        next_ord = trim_pane_messages_for_turn(pane, idx, keep_user_msg=False)
        pane.messages.append(
            MessageRecord(
                id=f"pending_u_{int(time.time() * 1000)}",
                chat_id=pane.chat_id or "",
                ordinal=next_ord,
                role="user",
                text=new_prompt,
                parts=(PartRecord(id="text_0", kind="text", text=new_prompt),),
                model=pane.model,
                effort=pane.effort,
            )
        )
        if ai_msg is not None:
            app.start_turn_stream(
                pane,
                lambda: app.backend.messages.edit(
                    pane.chat_id or "",
                    ai_msg.id,
                    new_prompt,
                    model=pane.model,
                    effort=pane.effort,
                ),
            )
        else:
            app.start_turn_stream(
                pane,
                lambda: app.backend.messages.send(
                    pane.chat_id or "",
                    new_prompt,
                    model=pane.model,
                    effort=pane.effort,
                ),
            )


# ---------------------------------------------------------------------------
# Project, @tag & /search handlers
# ---------------------------------------------------------------------------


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
    proj = await _resolve_project(app, pane.account_key, target, all_accounts=True)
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
    proj = await _resolve_project(app, pane.account_key, target, all_accounts=True)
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
    if len(args) < 2:
        app.notify_toast("Usage: /project-chat-open <project> <chat>")
        return
    proj = await _resolve_project(app, pane.account_key, args[0], all_accounts=True)
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    chat_query = " ".join(args[1:])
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
    proj = await _resolve_project(app, pane.account_key, args[0], all_accounts=True)
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    if pane.pending_create_task is not None and not pane.pending_create_task.done():
        pane.pending_create_task.cancel()
    pane.pending_create_task = None
    if pane.loading_task is not None and not pane.loading_task.done():
        pane.loading_task.cancel()
    pane.loading_task = None
    pane.loading_source = None
    old_chat_id = pane.chat_id
    if old_chat_id and not app.streams.is_streaming(old_chat_id):
        app._spawn_bg(app.backend.chats.evict(old_chat_id))
    if pane.account_key != proj.account_key:
        accounts = await app.completion_cache.get_accounts(app.backend)
        acc = next((a for a in accounts if a.key == proj.account_key), None)
        pane.account_key = proj.account_key
        pane.provider = acc.provider if acc is not None else ""
        pane.model = None
        pane.effort = None
    pane.chat_id = None
    pane.chat_title = " ".join(args[1:]) if len(args) > 1 else ""
    pane.temporary = False
    pane.project_id = proj.id
    pane.project_name = proj.name
    pane.messages.clear()
    pane.clear_live_stream()
    pane.has_older = False
    pane.oldest_ordinal = None
    pane.selected_turn_index = None
    pane.pending_action = None
    pane.pending_action_arg = ""
    pane.ephemeral_card = None
    app.sync_ui()
    app.schedule_precreate_chat(pane)


async def _h_project_create(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or not args:
        app.notify_toast("Usage: /project-create <name>")
        return
    proj = await app.backend.projects.create(pane.account_key, " ".join(args))
    app.completion_cache.set_projects(
        pane.account_key, await app.backend.projects.list(pane.account_key, sync=False)
    )
    app.notify_toast(f"Created project {proj.name}.")


async def _h_project_rename(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or len(args) < 2:
        app.notify_toast("Usage: /project-rename <project> <new_name>")
        return
    proj = await _resolve_project(app, pane.account_key, args[0])
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    updated = await app.backend.projects.rename(proj.id, " ".join(args[1:]))
    app.completion_cache.set_projects(
        pane.account_key, await app.backend.projects.list(pane.account_key, sync=False)
    )
    app.notify_toast(f"Renamed project to {updated.name}.")


async def _h_project_delete(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or not args:
        app.notify_toast("Usage: /project-delete <project>")
        return
    target = " ".join(args)
    proj = await _resolve_project(app, pane.account_key, target)
    if proj is None:
        app.notify_toast(f"Project not found: {target}")
        return
    await app.backend.projects.delete(proj.id)
    app.completion_cache.set_projects(
        pane.account_key, await app.backend.projects.list(pane.account_key, sync=False)
    )
    app.notify_toast(f"Deleted project {proj.name}.")


async def _h_project_instructions(
    app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]
) -> None:
    if not pane.account_key or len(args) < 2:
        app.notify_toast("Usage: /project-instructions <project> <text>")
        return
    proj = await _resolve_project(app, pane.account_key, args[0])
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    await app.backend.projects.set_instructions(proj.id, " ".join(args[1:]))
    app.completion_cache.set_projects(
        pane.account_key, await app.backend.projects.list(pane.account_key, sync=False)
    )
    app.notify_toast(f"Updated instructions for {proj.name}.")


async def _h_project_files(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or not args:
        app.notify_toast("Usage: /project-files <project>")
        return
    proj = await _resolve_project(app, pane.account_key, " ".join(args))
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
    proj = await _resolve_project(app, pane.account_key, args[0])
    if proj is None:
        app.notify_toast(f"Project not found: {args[0]}")
        return
    path = Path(" ".join(args[1:])).expanduser()
    await app.backend.projects.add_attachment(proj.id, path, name=path.name)
    app.notify_toast(f"Attached {path.name} to {proj.name}.")


async def _h_project_detach(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key or len(args) < 2:
        app.notify_toast("Usage: /project-detach <project> <attachment>")
        return
    proj = await _resolve_project(app, pane.account_key, args[0])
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


async def _h_tag_add(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if len(args) < 2:
        app.notify_toast("Usage: /tag-add <name> <value>")
        return
    tag = await app.backend.tags.set(args[0], " ".join(args[1:]))
    app.completion_cache.invalidate("tags")
    app.notify_toast(f"Saved @{tag.name}.")


async def _h_tag_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    custom = await app.completion_cache.get_tags(app.backend)
    lines = [f"- `@{t.name}` → `{t.value}`" for t in custom] or ["(no custom tags)"]
    pane.ephemeral_card = EphemeralCard(title="Custom @ Tags", body="\n".join(lines), kind="help")
    app.sync_ui()


async def _h_tag_remove(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /tag-remove <name>")
        return
    await app.backend.tags.delete(args[0])
    app.completion_cache.invalidate("tags")
    app.notify_toast(f"Removed @{args[0].lstrip('@')}.")


async def _h_search(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /search <query> [all|chats|messages|artifacts|sources]")
        return
    scope = "all"
    q_words = list(args)
    if len(q_words) >= 2 and q_words[-1].lower() in {
        "all",
        "chats",
        "messages",
        "artifacts",
        "sources",
    }:
        scope = q_words.pop().lower()
    hits = await app.backend.search.query(" ".join(q_words), scope=scope, limit=25)  # type: ignore[arg-type]
    if not hits:
        app.notify_toast("No search matches found.")
        return
    app.open_search_results_picker(" ".join(q_words), hits)


HANDLERS: dict[str, CommandHandler] = {
    "help": _h_help,
    "quit": _h_quit,
    "split": _h_split,
    "split-h": _h_split,
    "split-v": _h_split,
    "pane-close": _h_pane_close,
    "pane-focus": _h_pane_focus,
    "sidebar": _h_sidebar,
    "thinking": _h_thinking,
    "details": _h_details,
    "collapse-prompts": _h_collapse_prompts,
    "settings": _h_settings,
    "general": _h_settings,
    "theme": _h_theme,
    "lang": _h_lang,
    "shortcut": _h_shortcut_list,
    "shortcut-list": _h_shortcut_list,
    "shortcut-edit": _h_shortcut_edit,
    "shortcut-reset": _h_shortcut_reset,
    "sync": _h_sync,
    "chat-sync": _h_chat_sync,
    "update": _h_update,
    "account": _h_account,
    "account-list": _h_account_list,
    "account-add": _h_account_add,
    "account-cookies": _h_account_cookies,
    "account-update": _h_account_update,
    "account-disable": _h_account_toggle,
    "account-enable": _h_account_toggle,
    "account-remove": _h_account_remove,
    "account-auth": _h_account_auth,
    "account-logout": _h_account_logout,
    "account-status": _h_account_status,
    "account-sync": _h_account_sync,
    "auth": _h_auth,
    "model": _h_model,
    "effort": _h_effort,
    "tool": _h_tool,
    "research": _h_research,
    "attach": _h_attach,
    "attach-remove": _h_attach_remove,
    "attach-clear": _h_attach_clear,
    "attach-download": _h_attach_download,
    "artifact": _h_artifact_list,
    "artifact-open": _h_artifact_open_or_dl,
    "artifact-download": _h_artifact_open_or_dl,
    "artifact-close": _h_artifact_close,
    "downloads": _h_downloads,
    "download-remove": _h_download_remove,
    "chat": _h_chat_list,
    "chat-list": _h_chat_list,
    "chat-new": _h_chat_new,
    "chat-temp": _h_chat_new,
    "chat-close": _h_chat_close,
    "chat-top": _h_chat_top,
    "chat-bottom": _h_chat_bottom,
    "chat-prev": _h_chat_prev,
    "chat-next": _h_chat_next,
    "chat-older": _h_chat_older,
    "chat-open": _h_chat_open,
    "chat-rename": _h_chat_rename,
    "chat-delete": _h_chat_delete,
    "chat-move": _h_chat_move,
    "chat-download": _h_chat_download,
    "copy-chat": _h_copy_chat,
    "select": _h_select,
    "copy": _h_turn_action,
    "copy-response": _h_turn_action,
    "copy-message": _h_turn_action,
    "copy-think": _h_turn_action,
    "edit": _h_turn_action,
    "retry": _h_turn_action,
    "branch": _h_turn_action,
    "branch-split": _h_turn_action,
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
    "tag": _h_tag_list,
    "tag-list": _h_tag_list,
    "tag-add": _h_tag_add,
    "tag-remove": _h_tag_remove,
    "search": _h_search,
}
