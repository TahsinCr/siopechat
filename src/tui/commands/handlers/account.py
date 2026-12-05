"""Account, auth, model, effort, tool, and DeepResearch command handlers."""

from __future__ import annotations

import asyncio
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
        app.notify_toast("Usage: /account-add <name> <provider> [browser] [profile]")
        return
    name, prov_name = args[0], args[1]
    browser = args[2] if len(args) >= 3 else None
    if browser and browser.strip().lower() in ("default", "auto"):
        browser = None
    profile = " ".join(args[3:]).strip() or None if len(args) >= 4 else None
    try:
        kwargs: dict[str, Any] = {"label": name, "browser": browser}
        if profile is not None:
            kwargs["profile"] = profile
        info = await app.backend.accounts.add_from_browser(prov_name, **kwargs)
    except DuplicateSessionError as dup:
        app.notify_toast(app.lang.t("toast_duplicate_session", existing=dup.existing_account_key))
        return
    except Exception as exc:
        locked = _format_browser_auth_error(app, exc)
        app.notify_toast(locked or f"Account add failed: {exc}")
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
        locked = _format_browser_auth_error(app, exc)
        app.notify_toast(locked or f"Update failed: {exc}")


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
    profiles = await app.completion_cache.refresh_browser_profiles(app.backend)
    accounts = await app.completion_cache.get_accounts(app.backend)
    enabled_accs = [a for a in accounts if a.enabled]
    if not enabled_accs:
        app.notify_toast(f"Synced {len(profiles)} browser profile(s) (no enabled accounts).")
        return
    app.run_background_sync_now(account_key=None, notify=True)
    app.notify_toast(
        f"Syncing {len(enabled_accs)} account(s) and {len(profiles)} browser profile(s)…"
    )


_PROVIDER_LABELS: dict[str, str] = {
    "chatgpt": "ChatGPT",
    "gemini": "Gemini",
    "claude": "Claude",
    "grok": "Grok",
}


def _format_browser_auth_error(app: SiopeApp, error: object) -> str | None:
    if type(error).__name__ == "ProfilePermissionError":
        return app.lang.t("auth_profile_locked")
    text = str(error).lower()
    if any(
        token in text
        for token in (
            "profile file was denied",
            "used by another process",
            "profile_permission",
            "permission denied",
        )
    ):
        return app.lang.t("auth_profile_locked")
    return None


async def _h_auth(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    prov_arg = args[0].strip().lower() if args else "all"
    if prov_arg != "all" and prov_arg not in PROVIDERS:
        app.notify_toast(app.lang.t("auth_unknown_provider", provider=prov_arg))
        return
    browser_arg = args[1].strip().lower() if len(args) >= 2 else None
    if browser_arg in ("", "default", "auto"):
        browser_arg = None
    profile_arg = " ".join(args[2:]).strip() or None if len(args) >= 3 else None

    if prov_arg == "all":
        app.notify_toast(app.lang.t("auth_scanning"))
    else:
        app.notify_toast(
            app.lang.t("auth_scanning_provider", provider=_PROVIDER_LABELS.get(prov_arg, prov_arg))
        )

    try:
        res = await app.backend.accounts.auth_from_browser(
            prov_arg,
            browser=browser_arg,
            profile=profile_arg,
        )
    except Exception as exc:
        locked = _format_browser_auth_error(app, exc)
        app.notify_toast(locked or app.lang.t("auth_failed", error=exc))
        return

    added = list(res.get("added") or ())
    updated = list(res.get("updated") or ())
    errors = list(res.get("errors") or ())
    if not added and not updated:
        if errors:
            locked = next(
                (
                    localized
                    for err in errors
                    if (localized := _format_browser_auth_error(app, err)) is not None
                ),
                None,
            )
            msg = locked or errors[0]
        else:
            msg = app.lang.t("auth_none_found")
        app.notify_toast(msg)
        return

    for acc in added:
        acc_label = _PROVIDER_LABELS.get(getattr(acc, "provider", ""), getattr(acc, "provider", ""))
        app.notify_toast(app.lang.t("auth_provider_connected", provider=acc_label, account=acc.key))
        if not app.is_headless:
            await asyncio.sleep(0.45)
    for acc in updated:
        acc_label = _PROVIDER_LABELS.get(getattr(acc, "provider", ""), getattr(acc, "provider", ""))
        app.notify_toast(app.lang.t("auth_provider_updated", provider=acc_label, account=acc.key))
        if not app.is_headless:
            await asyncio.sleep(0.45)

    app.completion_cache.invalidate("accounts", "models")
    await app._refresh_accounts_cache()
    if not pane.account_key and added:
        await bind_pane_to_account(app, pane, added[0])
    connected_labels = list(
        dict.fromkeys(
            _PROVIDER_LABELS.get(getattr(a, "provider", ""), getattr(a, "provider", ""))
            for a in (*added, *updated)
        )
    )
    connected_keys = [a.key for a in (*added, *updated)]
    app.notify_toast(
        app.lang.t(
            "auth_completed",
            providers=", ".join(connected_labels),
            count=len(added) + len(updated),
            accounts=", ".join(connected_keys),
        )
    )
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
