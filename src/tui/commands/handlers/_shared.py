"""Shared command helpers: account/project/artifact resolution, cache refresh, and URL confirm."""

from __future__ import annotations

import os
import webbrowser
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from ...state import PaneState
from ...widgets.picker import PickerModel, PickerOption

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


def find_artifact(messages: list[Any], name: str) -> Any:
    for msg in reversed(messages):
        for art in msg.artifacts:
            if art.name == name or art.id == name:
                return art
    return None


async def refresh_account_chats_cache(app: SiopeApp, account_key: str | None) -> None:
    if account_key:
        page = await app.backend.chats.list(account_key, limit=5000, sync=False)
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
