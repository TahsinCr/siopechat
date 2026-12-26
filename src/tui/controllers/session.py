"""Session lifecycle, catalog loading, backend event routing, and chat opening controller."""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import TYPE_CHECKING, Any

from siopechat_backend import EventNames, MessageRecord

from .. import __version__
from ..commands.handlers import format_projects_card
from ..state import (
    MAX_PANES,
    SIDEBAR_TARGET_WIDTH,
    EphemeralCard,
    PaneState,
    SplitNode,
    WorkspaceManager,
)
from ..updater import check_package_update

if TYPE_CHECKING:
    from ..app import SiopeApp


class SessionController:
    """Manages startup restore, catalog warming, background diff-sync, and chat switching."""

    def __init__(self, app: SiopeApp) -> None:
        self.app = app

    async def load_models_catalog(self, account_key: str) -> bool:
        app = self.app
        models = await asyncio.wait_for(app.backend.models.list(account_key), timeout=8.0)
        app.completion_cache.set_models(account_key, models)
        if not models:
            return False
        pending = [
            pane
            for pane in app.workspace.panes.values()
            if pane.account_key == account_key and pane.model is None
        ]
        if not pending:
            return False
        accounts = await app.completion_cache.get_accounts(app.backend)
        account = next((acc for acc in accounts if acc.key == account_key), None)
        selection = (
            (account.default_model, account.default_effort)
            if account is not None and account.default_model
            else (models[0].id, models[0].default_effort)
        )
        updated = False
        for pane in pending:
            if pane.account_key == account_key and pane.model is None:
                pane.model, pane.effort = selection
                if account is not None and not pane.provider:
                    pane.provider = account.provider
                updated = True
        return updated

    async def load_projects_catalog(self, account_key: str) -> bool:
        app = self.app
        projects = await app.backend.projects.list(account_key, sync=False)
        app.completion_cache.set_projects(account_key, projects)
        names = {project.id: project.name for project in projects}
        updated = False
        for pane in app.workspace.panes.values():
            if pane.account_key == account_key and pane.project_id in names:
                name = names[pane.project_id]
                if pane.project_name != name:
                    pane.project_name = name
                    updated = True
        return updated

    async def load_chats_catalog(self, account_key: str) -> None:
        page = await self.app.backend.chats.list(account_key, limit=5000)
        self.app.completion_cache.set_chats(account_key, page.items)

    async def refresh_local_catalog_for(
        self,
        account_key: str,
        *,
        force_models: bool = False,
        force_projects: bool = False,
        force_chats: bool = False,
    ) -> None:
        cache = self.app.completion_cache
        reads = []
        if force_models or cache.get_models_cached(account_key) is None:
            reads.append(self.load_models_catalog(account_key))
        if force_projects or cache.get_projects_cached(account_key) is None:
            reads.append(self.load_projects_catalog(account_key))
        if force_chats or cache.get_chats_cached(account_key) is None:
            reads.append(self.load_chats_catalog(account_key))
        if reads:
            results = await asyncio.gather(*reads, return_exceptions=True)
            if any(result is True for result in results):
                self.app.sync_ui()

    async def startup_catalogs_and_sync(self, *, settings: Any = None) -> None:
        app = self.app
        try:
            accounts = await app.completion_cache.get_accounts(app.backend)
        except Exception:
            accounts = ()
        enabled = [a for a in accounts if a.enabled]
        await asyncio.gather(
            app.completion_cache.get_browser_profiles(app.backend),
            *(self.refresh_local_catalog_for(a.key) for a in enabled),
            return_exceptions=True,
        )
        auto_sync_chats = True
        check_updates = True
        if settings is None:
            with contextlib.suppress(Exception):
                settings = await app.backend.settings.get()
        if settings is not None:
            auto_sync_chats = bool(settings.auto_sync_chats)
            check_updates = bool(settings.check_updates_on_start)
        if check_updates:
            app._spawn_bg(self.check_update_on_startup())
        if auto_sync_chats:
            await self.run_background_sync(account_key=None, notify=False)

    async def check_update_on_startup(self) -> None:
        app = self.app
        if app.is_headless or os.environ.get("SIOPECHAT_NO_UPDATE_CHECK") == "1":
            return
        with contextlib.suppress(Exception):
            backend_ver = str(getattr(app, "backend_version", "") or "")
            app_task = check_package_update(app.backend, "siopechat", current_version=__version__)
            if backend_ver:
                info, back_info = await asyncio.gather(
                    app_task,
                    check_package_update(
                        app.backend, "siopechat-backend", current_version=backend_ver
                    ),
                )
            else:
                info = await app_task
                back_info = None

            if info.update_available and info.latest_version:
                app.available_update_version = info.latest_version
                app.backend_update_version = None
                app.sync_ui()
                app.notify_toast(app.lang.t("toast_update_available", version=info.latest_version))
            elif back_info is not None and back_info.update_available and back_info.latest_version:
                app.available_update_version = None
                app.backend_update_version = back_info.latest_version
                app.sync_ui()
            else:
                app.available_update_version = None
                app.backend_update_version = None

    def run_background_sync_now(
        self,
        *,
        account_key: str | None = None,
        chat_id: str | None = None,
        notify: bool = False,
    ) -> asyncio.Task[None]:
        task = self.app._spawn_bg(
            self.run_background_sync(account_key=account_key, chat_id=chat_id, notify=notify)
        )
        self.app._sync_bg_task = task
        return task

    async def run_background_sync(
        self,
        *,
        account_key: str | None = None,
        chat_id: str | None = None,
        notify: bool = False,
    ) -> None:
        app = self.app
        failures: set[str] = set()
        try:
            results = (
                {account_key: await app.backend.sync_account(account_key)}
                if account_key is not None
                else await app.backend.sync_all()
            )
            any_changed = any(
                r.chats_changed or r.projects_synced > 0 or r.models_synced > 0
                for r in results.values()
            )
            for result in results.values():
                failures.update(result.errors)
            refreshed = await asyncio.gather(
                *(
                    self.refresh_local_catalog_for(
                        k,
                        force_models=r.models_synced > 0,
                        force_projects=r.projects_synced > 0,
                        force_chats=bool(r.chats_changed),
                    )
                    for k, r in results.items()
                ),
                return_exceptions=True,
            )
            if any(isinstance(item, Exception) for item in refreshed):
                failures.add("catalog")
            if chat_id:
                pane = app._pane_for_chat(chat_id)
                if pane is None or not pane.temporary:
                    try:
                        chat_changed = await app.backend.chats.sync_chat(chat_id)
                        any_changed = any_changed or bool(chat_changed)
                    except Exception:
                        failures.add("chat")
        except Exception as exc:
            if notify:
                app.notify_toast(f"Sync failed: {exc}")
            return
        if any_changed or failures or notify:
            try:
                await self.refresh_accounts_cache()
            except Exception:
                failures.add("accounts")
        if notify and failures:
            app.notify_toast(f"Sync incomplete ({', '.join(sorted(failures))}).")
        elif notify:
            app.notify_toast(
                "Sync complete (updated)." if any_changed else "Sync complete (up to date)."
            )

    def run_chat_sync_now(self, chat_id: str, *, notify: bool = True) -> asyncio.Task[None]:
        app = self.app

        async def _job() -> None:
            try:
                changed = await app.backend.chats.sync_chat(chat_id)
            except Exception as exc:
                if notify:
                    app.notify_toast(f"Chat sync failed: {exc}")
                return
            if notify:
                app.notify_toast(
                    "Chat sync complete (updated)."
                    if changed
                    else "Chat sync complete (up to date)."
                )

        return app._spawn_bg(_job())

    async def refresh_projects_card(self) -> bool:
        app = self.app
        focused = app.workspace.focused
        card = focused.ephemeral_card
        if card is None or card.title != "Projects":
            return False
        projects = await app.completion_cache.get_all_projects(
            app.backend, prefer_account=focused.account_key
        )
        chats = await app.completion_cache.get_all_chats(
            app.backend, limit_per_account=5000, prefer_account=focused.account_key
        )
        if app.workspace.focused is not focused or focused.ephemeral_card is not card:
            return False
        focused.ephemeral_card = EphemeralCard(
            title=card.title, body=format_projects_card(app, projects, chats), kind="help"
        )
        return True

    async def handle_backend_event(self, envelope: Any) -> None:
        app = self.app
        ev = getattr(envelope, "event", envelope)
        etype = getattr(ev, "event_type", "")
        data = getattr(ev, "data", {}) or {}
        acc_key = getattr(ev, "account_key", None) or (
            data.get("account_key") if isinstance(data, dict) else None
        )

        if etype in {
            EventNames.ACCOUNT_ADDED,
            EventNames.ACCOUNT_UPDATED,
            EventNames.ACCOUNT_REMOVED,
            EventNames.ACCOUNT_AUTH_CHANGED,
            EventNames.ACCOUNT_AUTH_REQUIRED,
        }:
            with contextlib.suppress(Exception):
                await self.refresh_accounts_cache()
                if etype == EventNames.ACCOUNT_AUTH_REQUIRED:
                    app.notify_toast(app.lang.t("toast_auth_expired"))
                else:
                    app.sync_ui()
            return

        if etype == EventNames.UPDATE_AVAILABLE:
            latest = data.get("latest_version") if isinstance(data, dict) else None
            pkg = str(data.get("package_name") or "") if isinstance(data, dict) else ""
            if isinstance(latest, str) and latest:
                if pkg == "siopechat-backend":
                    if not app.available_update_version:
                        app.backend_update_version = latest
                        app.sync_ui()
                else:
                    app.available_update_version = latest
                    app.backend_update_version = None
                    app.sync_ui()
            return

        if etype == EventNames.MODELS_REFRESHED and acc_key:
            with contextlib.suppress(Exception):
                if await self.load_models_catalog(acc_key):
                    app.sync_ui()
            if app.picker.model is not None:
                focused = app.workspace.focused
                if app.picker.model.mode == "model" and (
                    not focused.messages or focused.account_key == acc_key
                ):
                    await app.open_model_picker()
                elif app.picker.model.mode == "effort" and focused.account_key == acc_key:
                    await app.open_effort_picker()
                elif app.picker.model.mode == "ac_arg":
                    await app.pickers.refresh_open_ac_picker()
            return

        if etype == EventNames.PROJECT_UPDATED and acc_key:
            with contextlib.suppress(Exception):
                pane_updated = await self.load_projects_catalog(acc_key)
                if (getattr(ev, "data", {}) or {}).get("action") != "synced":
                    await self.load_chats_catalog(acc_key)
                card_updated = await self.refresh_projects_card()
                if pane_updated or card_updated:
                    app.sync_ui()
                if app.picker.model is not None and app.picker.model.mode == "ac_arg":
                    await app.pickers.refresh_open_ac_picker()
            return

        if etype in {
            EventNames.CHAT_SYNCED,
            EventNames.CHAT_CREATED,
            EventNames.CHAT_UPDATED,
            EventNames.CHAT_DELETED,
        }:
            if acc_key:
                with contextlib.suppress(Exception):
                    await self.load_chats_catalog(acc_key)
                    if await self.refresh_projects_card():
                        app.sync_ui()
                if app.picker.model is not None and app.picker.model.mode == "ac_arg":
                    await app.pickers.refresh_open_ac_picker()
            data = getattr(ev, "data", {}) or {}
            cid = getattr(ev, "chat_id", None) or (
                data.get("chat_id") if isinstance(data, dict) else None
            )
            rebound_from = data.get("rebound_from") if isinstance(data, dict) else None
            if cid and isinstance(rebound_from, str):
                rebound_pane = app._pane_for_chat(rebound_from)
                if rebound_pane is not None:
                    rebound_pane.chat_id = cid
            if cid:
                target = app._pane_for_chat(cid)
                if target is not None:
                    if etype == EventNames.CHAT_DELETED:
                        target.reset_conversation()
                        app.sync_ui()
                        return
                    if etype == EventNames.CHAT_SYNCED and target.loading_source is not None:
                        return
                    should_reload = (
                        etype in {EventNames.CHAT_UPDATED, EventNames.CHAT_CREATED}
                        or bool(data.get("messages_changed"))
                        or bool(data.get("title_changed"))
                    )
                    if should_reload:
                        with contextlib.suppress(Exception):
                            messages_changed = etype == EventNames.CHAT_SYNCED and data.get(
                                "messages_changed"
                            )
                            win = None
                            if messages_changed:
                                win = await app.backend.chats.open(cid)
                                summary = win.chat
                            else:
                                summary = await app.backend.chats.get_summary(cid)
                            if app._pane_for_chat(cid) is not target:
                                return
                            proj_name = target.project_name
                            if summary.project_id and target.account_key:
                                projs = (
                                    app.completion_cache.get_projects_cached(target.account_key)
                                    or ()
                                )
                                proj_name = next(
                                    (pr.name for pr in projs if pr.id == summary.project_id),
                                    proj_name,
                                )
                            target.apply_summary(summary, project_name=proj_name)
                            if win is not None:
                                pending_tail = []
                                if target.streaming:
                                    user_ordinals: dict[str, int] = {}
                                    for message in win.messages:
                                        if message.role == "user":
                                            user_ordinals[message.text] = max(
                                                user_ordinals.get(message.text, -1),
                                                message.ordinal,
                                            )
                                    pending_tail = [
                                        m
                                        for m in target.messages
                                        if m.id.startswith("pending_u_")
                                        and m.ordinal > user_ordinals.get(m.text, -1)
                                    ]
                                first_ord = win.messages[0].ordinal if win.messages else None
                                prefix = (
                                    [m for m in target.messages if m.ordinal < first_ord]
                                    if first_ord is not None and target.messages
                                    else []
                                )
                                target.messages = [*prefix, *win.messages, *pending_tail]
                                if not prefix:
                                    target.has_older = win.has_older
                                    target.oldest_ordinal = win.oldest_ordinal
                            app.sync_ui(pane_id=target.pane_id)

    async def sanitize_restored_panes(self, *, settings: Any = None) -> None:
        app = self.app
        accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
        cfg = settings if settings is not None else await app.backend.settings.get()
        fallback = next((a for a in accounts if a.key == cfg.default_account_key), None)
        if fallback is None and accounts:
            fallback = accounts[0]
        acc_map = {a.key: a for a in accounts}
        for p in app.workspace.panes.values():
            if p.account_key and p.account_key not in acc_map:
                p.reset_conversation(
                    account_key=fallback.key if fallback else None,
                    provider=fallback.provider if fallback else "",
                    model=fallback.default_model if fallback else None,
                    effort=fallback.default_effort if fallback else None,
                )
            elif p.account_key in acc_map and not p.provider:
                p.provider = acc_map[p.account_key].provider

    async def refresh_accounts_cache(self) -> None:
        accounts = await self.app.backend.accounts.list()
        self.app._accounts_cache = {a.key: a.capabilities for a in accounts}
        self.app.completion_cache.set_accounts(accounts)

    async def init_default_pane(self, *, settings: Any = None) -> None:
        app = self.app
        accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
        pane = app.workspace.focused
        if not accounts:
            return
        cfg = settings if settings is not None else await app.backend.settings.get()
        chosen = next((a for a in accounts if a.key == cfg.default_account_key), accounts[0])
        pane.account_key = chosen.key
        pane.provider = chosen.provider
        pane.model = chosen.default_model
        pane.effort = chosen.default_effort
        if pane.model is None and chosen.enabled:
            cached_models = app.completion_cache.get_models_cached(chosen.key)
            if cached_models:
                pane.model = cached_models[0].id
                pane.effort = cached_models[0].default_effort
        if chosen.active_chat_id:
            with contextlib.suppress(Exception):
                await self.load_chat_into_pane(
                    pane.pane_id, chosen.active_chat_id, rebuild_sync=False
                )

    async def restore_session_layout(self) -> bool:
        app = self.app
        snapshot = app.layout_store.load()
        if snapshot is None:
            return False
        raw_root = snapshot.get("root")
        raw_panes = snapshot.get("panes")
        if not isinstance(raw_panes, dict) or not 1 <= len(raw_panes) <= MAX_PANES:
            return False

        mgr = WorkspaceManager()
        try:
            mgr.root = SplitNode.from_dict(raw_root)
            leaves = mgr.root.leaves()
        except (ValueError, RecursionError):
            return False
        if len(leaves) != len(raw_panes) or set(leaves) != raw_panes.keys():
            return False
        mgr.panes = {}
        max_seq = 1
        for pid, pinfo in raw_panes.items():
            if not isinstance(pinfo, dict):
                return False
            seq = pinfo.get("created_seq")
            if type(seq) is not int or seq < 1 or pid != f"pane_{seq}":
                return False
            if any(
                pinfo.get(name) is not None and not isinstance(pinfo[name], str)
                for name in ("account_key", "provider", "model", "effort", "chat_id")
            ):
                return False
            max_seq = max(max_seq, seq)
            mgr.panes[pid] = PaneState(
                pane_id=pid,
                created_seq=seq,
                account_key=pinfo.get("account_key"),
                provider=str(pinfo.get("provider") or ""),
                model=pinfo.get("model"),
                effort=pinfo.get("effort"),
                collapse_prompts=bool(pinfo.get("collapse_prompts", False)),
            )
        mgr._seq = max_seq
        focused_id = str(snapshot.get("focused_id") or "")
        mgr.focused_id = focused_id if focused_id in mgr.panes else next(iter(mgr.panes))
        app.workspace = mgr
        if snapshot.get("sidebar_open"):
            app.sidebar.is_open = True
            app.sidebar._current_width = SIDEBAR_TARGET_WIDTH
            app.sidebar.styles.width = SIDEBAR_TARGET_WIDTH
            app.sidebar.add_class("visible")

        seen_cids: set[str] = set()
        load_coros = []
        for pid, pinfo in raw_panes.items():
            cid = pinfo.get("chat_id")
            if isinstance(cid, str) and cid and cid not in seen_cids:
                seen_cids.add(cid)
                load_coros.append(self.load_chat_into_pane(pid, cid, rebuild_sync=False))
        if load_coros:
            await asyncio.gather(*load_coros, return_exceptions=True)
        return True

    async def apply_chat_model_and_effort(
        self, pane: PaneState, account_key: str, messages: list[MessageRecord]
    ) -> None:
        app = self.app
        chat_id = pane.chat_id
        last = next((msg for msg in reversed(messages) if msg.role != "user" and msg.model), None)
        chosen_model = last.model if last is not None else None
        chosen_effort = last.effort if last is not None else None
        if chosen_model is not None:
            pane.model, pane.effort = chosen_model, chosen_effort
            if chosen_effort is not None:
                return
        original_selection = (pane.model, pane.effort)
        if last is None:
            accounts = await app.completion_cache.get_accounts(app.backend)
            account = next((a for a in accounts if a.key == account_key), None)
            if account is not None and account.default_model:
                chosen_model, chosen_effort = account.default_model, account.default_effort

        if chosen_model is None or last is not None:
            models = app.completion_cache.get_models_cached(account_key)
            if not models:
                with contextlib.suppress(Exception):
                    models = await app.completion_cache.get_models(app.backend, account_key)
            if models and chosen_model is None:
                chosen_model, chosen_effort = models[0].id, models[0].default_effort
            elif models:
                matched = next((m for m in models if m.id == chosen_model), None)
                if matched is not None:
                    chosen_effort = matched.default_effort

        if (
            chosen_model is not None
            and (pane.model, pane.effort) == original_selection
            and pane.chat_id == chat_id
            and app.workspace.panes.get(pane.pane_id) is pane
        ):
            pane.model, pane.effort = chosen_model, chosen_effort

    def find_cached_chat_summary(self, chat_id: str) -> Any | None:
        for chats in self.app.completion_cache._chats.values():
            for ch in chats:
                if ch.id == chat_id:
                    return ch
        return None

    async def apply_loaded_window(self, pane: PaneState, chat_id: str, window: Any) -> None:
        app = self.app
        msgs = list(window.messages)
        has_more = await app._precompute_pane_turns_offthread(pane, msgs, max_turns=2)
        if pane.pane_id not in app.workspace.panes or pane.chat_id != chat_id:
            return
        view = app.grid.pane_views.get(pane.pane_id)
        if view is not None:
            view._defer_uncached_turns = has_more is not False
        pane.messages = msgs
        pane.has_older = window.has_older
        pane.oldest_ordinal = window.oldest_ordinal
        pane.apply_summary(window.chat, project_name=pane.project_name)
        pane.loading_source = None
        app.sync_ui(pane_id=pane.pane_id)
        if has_more is not False:
            app.schedule_deferred_precompute(pane)
        await self.apply_chat_model_and_effort(pane, window.chat.account_key, msgs)
        if pane.chat_id == chat_id and app.workspace.focused is pane:
            app._sync_chrome_only()

    async def open_chat_pipeline(
        self, pane: PaneState, chat_id: str, old_chat_id: str | None
    ) -> None:
        app = self.app
        try:
            await asyncio.sleep(0)
            if pane.pane_id not in app.workspace.panes or pane.chat_id != chat_id:
                return
            if (
                old_chat_id
                and old_chat_id != chat_id
                and not old_chat_id.startswith("pane_")
                and not app.streams.is_streaming(old_chat_id)
            ):
                await app.safe_evict_chat(old_chat_id)

            window = await app.backend.chats.open(chat_id)
            if pane.pane_id not in app.workspace.panes or pane.chat_id != chat_id:
                return

            if window.messages or window.chat.temporary or not window.chat.remote_id:
                await self.apply_loaded_window(pane, chat_id, window)
                if not window.chat.temporary:
                    app._spawn_bg(app.stream.safe_sync_chat(chat_id))
                return

            pane.loading_source = "remote"
            app.sync_ui()
            await asyncio.sleep(0)
            await app.backend.chats.sync_chat(chat_id)
            window = await app.backend.chats.open(chat_id)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if pane.chat_id == chat_id:
                pane.loading_source = None
                app.sync_ui()
                app.notify_toast(f"Error: {exc}")
            return

        if pane.pane_id not in app.workspace.panes or pane.chat_id != chat_id:
            return
        await self.apply_loaded_window(pane, chat_id, window)

    async def load_chat_into_pane(
        self,
        pane_id: str,
        chat_id: str,
        *,
        rebuild_sync: bool = True,
    ) -> None:
        app = self.app
        existing_pane = app.workspace.find_pane_for_chat(chat_id)
        if existing_pane is not None and existing_pane != pane_id:
            app.workspace.focused_id = existing_pane
            app.notify_toast(app.lang.t("toast_duplicate_chat"))
            return

        pane = app.workspace.panes[pane_id]
        old_chat_id = pane.chat_id
        pane.cancel_background_tasks()
        pane.conversation_generation += 1
        load_gen = pane.conversation_generation

        summary = self.find_cached_chat_summary(chat_id)
        if summary is None:
            summary = await app.backend.chats.get_summary(chat_id)
            if (
                app.workspace.panes.get(pane_id) is not pane
                or pane.conversation_generation != load_gen
            ):
                return
        proj_name: str | None = None
        if summary.project_id:
            cached_projs = app.completion_cache.get_projects_cached(summary.account_key)
            if not cached_projs:
                cached_projs = await app.backend.projects.list(summary.account_key, sync=False)
                if (
                    app.workspace.panes.get(pane_id) is not pane
                    or pane.conversation_generation != load_gen
                ):
                    return
            for p in cached_projs:
                if p.id == summary.project_id:
                    proj_name = p.name
                    break

        dup_pane = app.workspace.find_pane_for_chat(chat_id)
        if dup_pane is not None and dup_pane != pane_id:
            app.workspace.focused_id = dup_pane
            app.notify_toast(app.lang.t("toast_duplicate_chat"))
            return

        pane.reset_conversation(
            model=None if pane.account_key != summary.account_key else pane.model,
            effort=None if pane.account_key != summary.account_key else pane.effort,
        )
        pane.apply_summary(summary, project_name=proj_name)
        pane.loading_source = "db"
        if rebuild_sync:
            app.sync_ui()

        pane.loading_task = app._spawn_bg(self.open_chat_pipeline(pane, chat_id, old_chat_id))
