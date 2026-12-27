"""Shared command helpers: account/project/artifact resolution, cache refresh, and URL confirm."""

from __future__ import annotations

import os
import webbrowser
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from ...state import PaneState
from ...widgets.picker import PickerModel, PickerOption
from ..completer import resolve_model_effort, sort_models_latest_first

if TYPE_CHECKING:
    from ...app import SiopeApp

CommandHandler = Callable[["SiopeApp", PaneState, str, list[str]], Awaitable[None]]

PROVIDERS: tuple[str, ...] = ("chatgpt", "gemini", "claude", "grok")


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


async def ensure_compatible_model_for_pane(
    app: SiopeApp,
    pane: PaneState,
    *,
    temporary: bool = False,
    project_only: bool = False,
) -> None:
    """Switch away from incompatible work-mode models and notify the user."""
    if not pane.account_key or (not temporary and not project_only):
        return
    models = await app.completion_cache.get_models(app.backend, pane.account_key, prefer_cache=True)
    current = next((m for m in models if m.id == pane.model), None)
    if current is None:
        return
    blocked = (temporary and not getattr(current, "supports_temporary", True)) or (
        project_only and not getattr(current, "supports_project_only", True)
    )
    if not blocked:
        return
    compatible = sort_models_latest_first(
        [
            m
            for m in models
            if (not temporary or getattr(m, "supports_temporary", True))
            and (not project_only or getattr(m, "supports_project_only", True))
        ]
    )
    if not compatible:
        return
    fallback = compatible[0]
    target_eff = next(
        (e.id for e in getattr(fallback, "efforts", ()) or () if e.id == "instant"),
        fallback.default_effort,
    )
    pane.model, pane.effort = resolve_model_effort(fallback, target_eff)
    label = f"{fallback.title} ({target_eff})" if target_eff else str(fallback.title)
    key = "model_switched_temporary" if temporary else "model_switched_project_only"
    app.notify_toast(app.lang.t(key, model=label))


async def bind_pane_to_account(app: SiopeApp, pane: PaneState, info: Any) -> None:
    pane.account_key = info.key
    pane.provider = info.provider
    pane.model = info.default_model
    pane.effort = info.default_effort
    if pane.model is None and info.enabled:
        models = await app.completion_cache.get_models(app.backend, info.key, prefer_cache=False)
        if models:
            pane.model = models[0].id
            pane.effort = models[0].default_effort


async def resolve_account_key(app: SiopeApp, token: str) -> str:
    accounts = await app.completion_cache.get_accounts(app.backend)
    for a in accounts:
        if a.key == token or a.label.lower() == token.lower():
            return a.key
    return token


async def resolve_project(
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


def parse_multi_delete_queries(app: SiopeApp, cmd_name: str, args: list[str]) -> list[str] | None:
    """Validate strict quoting when 2+ arguments are passed to a multi-delete command."""
    if not args:
        return []
    pairs = getattr(app, "_current_cmd_tokens_quoted", None)
    if pairs is None or len(pairs) != len(args):
        pairs = [(a, True) for a in args]
    if len(pairs) >= 2 and any(not quoted for _, quoted in pairs):
        app.notify_toast(app.lang.t("toast_delete_requires_quotes", cmd=cmd_name))
        return None
    return [v.strip() for v, _ in pairs if v.strip()]


async def confirm_and_run_deletes(
    app: SiopeApp,
    targets: list[Any],
    *,
    not_found: list[str],
    ambiguous: bool,
    force_confirm: bool,
    label_fn: Callable[[Any], str],
    delete_one: Callable[[Any], Awaitable[bool]],
    on_done: Callable[[int, list[str]], Awaitable[None]] | None = None,
) -> None:
    """Run batch deletion with inline Yes/No confirm when multi, ambiguous, or critical."""
    if not targets:
        missing = ", ".join(not_found)
        app.notify_toast(app.lang.t("toast_delete_none_found", items=missing))
        return

    async def _execute() -> None:
        deleted = 0
        failed: list[str] = []
        for item in targets:
            try:
                ok = await delete_one(item)
                if ok:
                    deleted += 1
                else:
                    failed.append(label_fn(item))
            except Exception:
                failed.append(label_fn(item))
        if on_done is not None:
            await on_done(deleted, failed)
        missing_count = len(not_found) + len(failed)
        if missing_count:
            app.notify_toast(
                app.lang.t("toast_delete_summary_partial", deleted=deleted, failed=missing_count)
            )
        else:
            app.notify_toast(app.lang.t("toast_delete_summary", deleted=deleted))

    needs_confirm = force_confirm or len(targets) >= 2 or ambiguous
    if not needs_confirm:
        await _execute()
        return

    labels = [label_fn(t) for t in targets]
    preview = ", ".join(labels[:4])
    if len(labels) > 4:
        preview += f" (+{len(labels) - 4})"
    if ambiguous:
        question = app.lang.t("delete_confirm_ambiguous", count=len(targets), names=preview)
    elif len(targets) == 1:
        question = app.lang.t("delete_confirm_single", name=preview)
    else:
        question = app.lang.t("delete_confirm_multi", count=len(targets), names=preview)

    app.pickers.open_confirm_picker(
        question=question,
        yes_label=app.lang.t("confirm_yes"),
        no_label=app.lang.t("confirm_no"),
        on_yes=_execute,
        on_no=lambda: app.notify_toast(app.lang.t("toast_delete_cancelled")),
    )


def find_artifact(messages: list[Any], name: str) -> Any:
    for msg in reversed(messages):
        for art in msg.artifacts:
            if art.name == name or art.id == name:
                return art
    return None


async def refresh_account_chats_cache(app: SiopeApp, account_key: str | None) -> None:
    if account_key:
        page = await app.backend.chats.list(account_key, limit=5000)
        app.completion_cache.set_chats(account_key, page.items)


async def refresh_account_projects_cache(app: SiopeApp, account_key: str | None) -> None:
    if account_key:
        app.completion_cache.set_projects(
            account_key, await app.backend.projects.list(account_key, sync=False)
        )


async def after_account_added(app: SiopeApp, pane: PaneState, info: Any) -> None:
    app.completion_cache.invalidate("accounts", "models")
    await app._refresh_accounts_cache()
    pane.account_key = info.key
    pane.provider = info.provider
    models = await app.completion_cache.get_models(app.backend, info.key, prefer_cache=False)
    if models:
        pane.model = models[0].id
        pane.effort = models[0].default_effort
    if not app.is_headless and hasattr(app, "run_background_sync_now"):
        app.run_background_sync_now(account_key=info.key, chat_id=None, notify=False)
    app.notify_toast(f"Added account {info.key}.")
    app.sync_ui()
