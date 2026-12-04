"""Account, auth, model, effort, tool, and DeepResearch command handlers."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from siopechat_backend import DuplicateSessionError

from ...state import EphemeralCard, PaneState
from ..completer import eligible_models_for_pane
from ._shared import PROVIDERS, after_account_added, bind_pane_to_account, resolve_account_key

if TYPE_CHECKING:
    from ...app import SiopeApp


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
    await after_account_added(app, pane, info)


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
    await after_account_added(app, pane, info)


async def _h_account_update(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-update <account> [browser]")
        return
    target_key = await resolve_account_key(app, args[0])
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
    target_key = await resolve_account_key(app, args[0])
    enabled = cmd == "account-enable"
    await app.backend.accounts.set_enabled(target_key, enabled)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(f"{'Enabled' if enabled else 'Disabled'} {target_key}.")


async def _h_account_remove(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-remove <account>")
        return
    target_key = await resolve_account_key(app, args[0])
    await app.backend.accounts.remove(target_key)
    app.completion_cache.invalidate("all")
    await app._refresh_accounts_cache()
    remaining = await app.completion_cache.get_accounts(app.backend)
    fallback = remaining[0] if remaining else None
    for p_state in app.workspace.panes.values():
        if p_state.account_key == target_key:
            p_state.reset_conversation(
                account_key=fallback.key if fallback else None,
                provider=fallback.provider if fallback else "",
                model=fallback.default_model if fallback else None,
                effort=fallback.default_effort if fallback else None,
            )
    app.notify_toast(f"Removed {target_key}.")
    app.sync_ui()


async def _h_account_auth(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-auth <account>")
        return
    target_key = await resolve_account_key(app, args[0])
    status_acc = await app.backend.accounts.authenticate(target_key)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(f"Auth status for {status_acc.key}: {status_acc.session_state}")


async def _h_account_logout(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /account-logout <account>")
        return
    target_key = await resolve_account_key(app, args[0])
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
    target_key = await resolve_account_key(app, raw_target)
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
        if prov_arg not in PROVIDERS:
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
            await bind_pane_to_account(app, pane, info)
        verb = "Updated" if kind == "updated" else "Authenticated and added"
        app.notify_toast(f"{verb} {info.key}.")
        app.sync_ui()
        return

    added_keys: list[str] = []
    updated_keys: list[str] = []
    first_added: Any = None
    for prov in PROVIDERS:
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
        await bind_pane_to_account(app, pane, first_added)
    parts: list[str] = []
    if added_keys:
        parts.append(f"added: {', '.join(added_keys)}")
    if updated_keys:
        parts.append(f"updated: {', '.join(updated_keys)}")
    app.notify_toast("Auth " + " · ".join(parts))
    app.sync_ui()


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


ACCOUNT_HANDLERS = {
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
}
