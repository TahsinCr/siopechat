"""Account, auth, model, effort, tool, and DeepResearch command handlers."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from siopechat_backend import DuplicateSessionError

from ...state import EphemeralCard, PaneState
from ..completer import (
    eligible_models_for_pane,
    find_model_entry,
    resolve_model_effort,
    sort_models_latest_first,
)
from ..flags import parse_flags_for_command
from ..registry import TOOL_CAPABILITY_BY_NAME
from ._shared import (
    PROVIDERS,
    after_account_added,
    bind_pane_to_account,
    collect_delete_targets,
    confirm_and_run_deletes,
    parse_multi_delete_queries,
    resolve_account_key,
)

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
    if len(args) < 3:
        app.notify_toast("Usage: /account-add <name> <provider> <cookies_path>")
        return
    name, prov_name, path_arg = args[0], args[1], " ".join(args[2:])
    cookie_path = Path(path_arg).expanduser()
    try:
        info = await app.backend.accounts.import_cookie_file(prov_name, cookie_path, label=name)
    except DuplicateSessionError as dup:
        app.notify_toast(app.lang.t("toast_duplicate_session", existing=dup.existing_account_key))
        return
    except Exception as exc:
        app.notify_toast(f"Account add failed: {exc}")
        return
    await after_account_added(app, pane, info)


async def _h_account_update(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    terms = parsed.positional
    if len(terms) < 2:
        app.notify_toast("Usage: /account-update <account> <new_name>")
        return
    target_key = await resolve_account_key(app, terms[0], provider_q=parsed.get("wp"))
    if getattr(app, "_last_resolve_ambiguous", False):
        return
    new_name = " ".join(terms[1:]).strip()
    if not new_name:
        app.notify_toast("Usage: /account-update <account> <new_name>")
        return
    try:
        updated = await app.backend.accounts.rename(target_key, new_name)
        app.completion_cache.invalidate("accounts")
        await app._refresh_accounts_cache()
        app.notify_toast(app.lang.t("account_renamed", account=updated.key, name=updated.label))
    except Exception as exc:
        app.notify_toast(f"Rename failed: {exc}")


async def _h_account_toggle(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    if not parsed.positional:
        app.notify_toast(f"Usage: /{cmd} <account>")
        return
    target_key = await resolve_account_key(app, parsed.positional[0], provider_q=parsed.get("wp"))
    if getattr(app, "_last_resolve_ambiguous", False):
        return
    enabled = cmd == "account-enable"
    await app.backend.accounts.set_enabled(target_key, enabled)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(f"{'Enabled' if enabled else 'Disabled'} {target_key}.")


async def _h_account_delete(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast('Usage: /account-delete "<account>" ["<account2>" ...]')
        return
    parsed = parse_flags_for_command(cmd, args)
    queries = parse_multi_delete_queries(app, cmd, args)
    if not queries:
        return
    accounts = await app.completion_cache.get_accounts(app.backend)
    targets, not_found, ambiguous = collect_delete_targets(
        list(accounts),
        queries,
        id_fn=lambda a: a.key,
        name_fn=lambda a: a.label or a.provider,
        account_fn=lambda a: a.key,
        provider_q=parsed.get("wp"),
    )

    deleted_keys: set[str] = set()

    async def _delete_one(acc: Any) -> bool:
        await app.backend.accounts.remove(acc.key)
        deleted_keys.add(acc.key)
        return True

    async def _on_done(_deleted: int, _failed: list[str]) -> None:
        app.completion_cache.invalidate("all")
        await app._refresh_accounts_cache()
        remaining = await app.completion_cache.get_accounts(app.backend)
        fallback = remaining[0] if remaining else None
        for p_state in app.workspace.panes.values():
            if p_state.account_key in deleted_keys:
                if p_state.streaming or app.streams.is_pane_streaming(p_state):
                    await app.cancel_active_stream(p_state)
                p_state.cancel_background_tasks()
                p_state.reset_conversation(
                    account_key=fallback.key if fallback else None,
                    provider=fallback.provider if fallback else "",
                    model=fallback.default_model if fallback else None,
                    effort=fallback.default_effort if fallback else None,
                )
        app.sync_ui()

    await confirm_and_run_deletes(
        app,
        targets,
        not_found=not_found,
        ambiguous=ambiguous,
        force_confirm=True,
        label_fn=lambda a: str(a.key),
        delete_one=_delete_one,
        on_done=_on_done,
    )


async def _h_account_verify(app: SiopeApp, _pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    if not parsed.positional:
        app.notify_toast("Usage: /account-verify <account>")
        return
    target_key = await resolve_account_key(app, parsed.positional[0], provider_q=parsed.get("wp"))
    if getattr(app, "_last_resolve_ambiguous", False):
        return
    try:
        res = await app.backend.accounts.verify(target_key)
    except Exception as exc:
        guided = _format_browser_auth_error(app, exc)
        app.notify_toast(guided or app.lang.t("auth_failed", error=exc))
        return
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    acc = res.account
    if res.refreshed:
        app.notify_toast(
            app.lang.t("account_verify_refreshed", account=acc.key, method=res.method or "cookies")
        )
    elif res.method == "manual":
        app.notify_toast(app.lang.t("account_verify_manual", account=acc.key))
    else:
        app.notify_toast(app.lang.t("account_verify_ok", account=acc.key, state=acc.session_state))
    app.sync_ui()


async def _h_account_status(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command(cmd, args)
    raw_target = parsed.positional[0] if parsed.positional else pane.account_key
    if not raw_target:
        app.notify_toast("No active account selected.")
        return
    target_key = await resolve_account_key(app, raw_target, provider_q=parsed.get("wp"))
    if getattr(app, "_last_resolve_ambiguous", False):
        return
    info = await app.backend.accounts.get(target_key)
    app.completion_cache.invalidate("accounts")
    await app._refresh_accounts_cache()
    app.notify_toast(
        f"{info.key}: {info.session_state} ({'enabled' if info.enabled else 'disabled'})"
    )


_PROVIDER_LABELS: dict[str, str] = {
    "chatgpt": "ChatGPT",
    "gemini": "Gemini",
    "claude": "Claude",
    "grok": "Grok",
}


def _format_browser_auth_error(app: SiopeApp, error: object) -> str | None:
    err_type = type(error).__name__
    detail_code = str(getattr(error, "detail_code", None) or "").lower()
    text = str(error).lower()
    if (
        err_type == "ProfilePermissionError"
        or detail_code in {"profile_permission", "profile_locked", "permission_denied"}
        or any(
            token in text
            for token in (
                "profile file was denied",
                "used by another process",
                "profile_permission",
                "permission denied",
            )
        )
    ):
        return app.lang.t("auth_profile_locked")
    if (
        err_type == "ProfileDecryptionError"
        or detail_code in {"profile_decryption", "decryption_failed", "app_bound_encryption"}
        or any(
            token in text
            for token in (
                "could not decrypt",
                "decrypt",
                "dpapi",
                "app-bound",
                "keyring",
            )
        )
    ):
        return app.lang.t("auth_v20_decrypt_failed")
    if (
        err_type == "ProfileDependencyError"
        or detail_code in {"profile_dependency", "browser_not_found"}
        or any(
            token in text
            for token in (
                "no supported chromium browser",
                "wp_browser_bin",
            )
        )
    ):
        return app.lang.t("auth_browser_not_found")
    return None


def _pick_auth_error(app: SiopeApp, errors: list[str]) -> str:
    locked = next(
        (
            localized
            for err in errors
            if (localized := _format_browser_auth_error(app, err)) is not None
        ),
        None,
    )
    return locked or "; ".join(dict.fromkeys(errors))


async def _h_auth(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if args and args[0].strip().lower() == "login":
        if len(args) < 2:
            app.notify_toast(app.lang.t("auth_login_usage"))
            return
        prov_arg = args[1].strip().lower()
        if prov_arg == "all" or prov_arg not in PROVIDERS:
            app.notify_toast(app.lang.t("auth_login_usage"))
            return
        browser_arg = args[2].strip().lower() if len(args) >= 3 else None
        if browser_arg in ("", "default", "auto"):
            browser_arg = None
        profile_arg = " ".join(args[3:]).strip() or None if len(args) >= 4 else None
        app.notify_toast(
            app.lang.t("auth_login_opening", provider=_PROVIDER_LABELS.get(prov_arg, prov_arg))
        )
        try:
            if profile_arg is not None:
                logged_in = await app.backend.accounts.auth_login(
                    prov_arg, browser=browser_arg, profile_id=profile_arg
                )
            else:
                logged_in = await app.backend.accounts.auth_login(prov_arg, browser=browser_arg)
        except Exception as exc:
            guided = _format_browser_auth_error(app, exc)
            app.notify_toast(guided or app.lang.t("auth_failed", error=exc))
            return
        added = [logged_in]
        updated = []
        errors = []
    else:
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
                app.lang.t(
                    "auth_scanning_provider", provider=_PROVIDER_LABELS.get(prov_arg, prov_arg)
                )
            )

        try:
            report = await app.backend.accounts.auth_from_browser(
                prov_arg,
                browser=browser_arg,
                profile_id=profile_arg,
            )
        except Exception as exc:
            guided = _format_browser_auth_error(app, exc)
            app.notify_toast(guided or app.lang.t("auth_failed", error=exc))
            return
        added = list(report.added)
        updated = list(report.updated)
        errors = [e.message for e in report.errors]
    if not added and not updated:
        msg = _pick_auth_error(app, errors) if errors else app.lang.t("auth_none_found")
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
    if not app.is_headless and hasattr(app, "run_background_sync_now"):
        for acc in (*added, *updated):
            app.run_background_sync_now(account_key=acc.key, chat_id=None, notify=False)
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
    if errors:
        if not app.is_headless:
            await asyncio.sleep(0.45)
        app.notify_toast(_pick_auth_error(app, errors))
    app.sync_ui()


def _model_matches_query(model: object, q_model: str) -> bool:
    if str(getattr(model, "id", "")).lower() == q_model:
        return True
    if str(getattr(model, "title", "")).lower() == q_model:
        return True
    members = getattr(model, "_member_ids", None)
    return bool(members and any(str(mid).lower() == q_model for mid in members))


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
            if a.key == pane.account_key and _model_matches_query(m, q_model)
        ),
        None,
    ) or next(
        ((a, m) for a, m in pairs if _model_matches_query(m, q_model)),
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
    elif getattr(target_m, "_member_ids", None) and str(target_m.id).lower() != q_model:
        member_eff = next(
            (
                e.id
                for e in target_m.efforts
                if str(getattr(e, "target_model", "")).lower() == q_model
            ),
            None,
        )
        if member_eff is not None:
            chosen_effort = member_eff
    if pane.account_key != acc.key:
        if pane.chat_id and not pane.messages:
            pane.chat_id = None
            pane.chat_title = ""
        pane.account_key = acc.key
        pane.provider = acc.provider
    real_model, real_effort = resolve_model_effort(target_m, chosen_effort)
    pane.model = real_model
    pane.effort = real_effort
    await app.backend.accounts.set_preferences(
        acc.key, default_model=real_model, default_effort=real_effort
    )
    app.sync_ui()


async def _h_effort(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not pane.account_key:
        app.notify_toast("Add or select an account first.")
        return
    if args:
        models = sort_models_latest_first(
            await app.completion_cache.get_models(app.backend, pane.account_key, prefer_cache=True)
        )
        current = find_model_entry(models, pane.model)
        if current is not None:
            q_eff = args[0].strip().lower()
            if current.efforts:
                eff_match = next(
                    (
                        e.id
                        for e in current.efforts
                        if e.id.lower() == q_eff or e.name.lower() == q_eff
                    ),
                    None,
                )
                if eff_match is None:
                    app.notify_toast(f"Invalid effort '{args[0]}' for {current.id}.")
                    return
                real_model, real_effort = resolve_model_effort(current, eff_match)
            else:
                real_model, real_effort = resolve_model_effort(current, args[0])
            pane.model = real_model
            pane.effort = real_effort
            await app.backend.accounts.set_preferences(
                pane.account_key, default_model=real_model, default_effort=real_effort
            )
        else:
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
    elif choice in TOOL_CAPABILITY_BY_NAME:
        caps = app.capabilities_for(pane.account_key)
        required_cap = TOOL_CAPABILITY_BY_NAME[choice]
        if (
            caps
            and any(c in caps for c in TOOL_CAPABILITY_BY_NAME.values())
            and required_cap not in caps
        ):
            app.notify_toast(f"Tool '{choice}' is not supported by the active account.")
            return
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
    state_label = rec.status if rec is not None else "done"
    app.notify_toast(f"Research {sub}: {state_label}")


ACCOUNT_HANDLERS = {
    "account": _h_account,
    "account-list": _h_account_list,
    "account-add": _h_account_add,
    "account-update": _h_account_update,
    "account-disable": _h_account_toggle,
    "account-enable": _h_account_toggle,
    "account-delete": _h_account_delete,
    "account-verify": _h_account_verify,
    "account-status": _h_account_status,
    "auth": _h_auth,
    "model": _h_model,
    "effort": _h_effort,
    "tool": _h_tool,
    "research": _h_research,
}
