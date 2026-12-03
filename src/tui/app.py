"""SiopeApp: Textual v2 orchestrator for split panes, sidebar, composer, Esc stack, and streams."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
import time
from bisect import bisect_right
from typing import Any, Literal

from siopechat_backend import (
    EventNames,
    MessageRecord,
    PartRecord,
    SiopeBackend,
    StreamUpdate,
    UserAttachmentRecord,
)
from textual import events
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.widgets import Static

from . import __version__
from .commands.completer import (
    CompletionCache,
    build_at_picker,
    build_slash_picker,
    eligible_models_for_pane,
    should_auto_execute_arg_payload,
)
from .commands.handlers import (
    apply_turn_action,
    confirm_and_open_url,
    execute_command,
    format_projects_card,
    trim_pane_messages_for_turn,
)
from .commands.registry import COMMAND_BY_NAME
from .commands.tags import expand_tags_for_send
from .lang import LanguageBundle, load_language
from .markdown import format_preview_card_body, format_tool_trace_line
from .mascot import MascotRenderer
from .shortcuts import (
    CHORD_PREFIX,
    EXTRA_BINDABLE_ACTIONS,
    LOCKED_KEY_DESCRIPTIONS,
    SYSTEM_LOCKED_KEYS,
    ShortcutManager,
    locked_action_for_key,
    normalize_key,
)
from .state import (
    SIDEBAR_TARGET_WIDTH,
    EphemeralCard,
    PaneState,
    SessionLayoutStore,
    SplitNode,
    StreamManager,
    WorkspaceManager,
)
from .theme import DEFAULT_THEME, THEMES, Theme, build_tcss, get_theme
from .widgets.chat_pane import ChatPaneView, build_turn_cache_key, precompute_turns_for_pane
from .widgets.composer import ComposerWidget
from .widgets.picker import InlinePicker, PickerModel, PickerOption
from .widgets.sidebar import RightSidebar
from .widgets.status_bar import StatusBarWidget, StreamingBarWidget
from .widgets.workspace import WorkspaceGrid

_SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


class SiopeApp(App[None]):
    """Zero-popup, Textual split-pane workspace powered cleanly by SiopeBackend."""

    ENABLE_COMMAND_PALETTE = False

    def __init__(self, backend: SiopeBackend) -> None:
        App.__init__(self, ansi_color=True)
        self.backend = backend
        cfg = backend.settings.get()
        theme_name = str(cfg.extra.get("theme", DEFAULT_THEME))
        self.app_theme: Theme = get_theme(theme_name)
        self.lang: LanguageBundle = load_language(cfg.language)
        self.show_thinking: bool = bool(cfg.extra.get("show_thinking", False))
        self.shortcuts = ShortcutManager.from_settings_extra(cfg.extra)
        self.mascot = MascotRenderer()
        self.workspace = WorkspaceManager()
        self.streams = StreamManager()
        self.layout_store = SessionLayoutStore(backend.paths.config_dir / "session_layout.json")

        self._accounts_cache: dict[str, tuple[str, ...]] = {}
        self.completion_cache = CompletionCache()
        self._last_cols = 0
        self._frame_idx = 0
        self._anim_half_tick = False
        self._last_esc_t = 0.0
        self._tick_timer: Any = None
        self._resize_task: asyncio.Task[None] | None = None
        self._input_seq = 0
        self._dismissed_ac_text: str | None = None
        self._shortcut_capture: dict[str, str | None] | None = None
        self._chord_prefix: str | None = None
        self._capture_chord_pending: bool = False
        self._picker_task: asyncio.Task[None] | None = None
        self._event_sub: Any = None
        self._sync_bg_task: asyncio.Task[None] | None = None
        self._deferred_precompute_task: asyncio.Task[None] | None = None
        self._scroll_upgrade_tasks: dict[str, asyncio.Task[None]] = {}
        self._layout_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task[None]] = set()

        self.grid = WorkspaceGrid()
        self.sidebar = RightSidebar(theme=self.app_theme, lang=self.lang)
        self.picker = InlinePicker(theme=self.app_theme)
        self.streaming_bar = StreamingBarWidget(
            theme=self.app_theme, lang=self.lang, mascot=self.mascot
        )
        self.top_rule = Static("", id="composer-top-rule")
        self.composer_sigil = Static(" › ", id="composer-sigil")
        self.bot_rule = Static("", id="composer-bottom-rule")
        self.composer = ComposerWidget(
            theme=self.app_theme,
            capabilities_fn=lambda: self.capabilities_for(self.workspace.focused.account_key),
            picker_open_fn=lambda: self.picker.model is not None,
            on_picker_key=self._handle_picker_key,
            on_copy_key=self._handle_copy_key,
            on_tab_fallback=self._cycle_turn_selection_via_tab,
            on_up_down_fallback=self._move_turn_selection_via_arrows,
            on_shortcut_key=self._dispatch_bound_shortcut_from_composer,
            on_capture_key=self._handle_shortcut_capture_key,
            on_escape_key=self._handle_escape_stack,
            chord_active_fn=lambda: self._chord_prefix is not None,
            placeholder=self.lang.t("composer_placeholder"),
        )
        self.status_bar = StatusBarWidget(theme=self.app_theme, lang=self.lang)

    def _spawn_bg(self, coro: Any) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task[None]) -> None:
            self._bg_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                self.notify_toast(f"Error: {exc}")

        task.add_done_callback(_done)
        return task

    def compose(self) -> ComposeResult:
        with Horizontal(id="main-row"):
            yield self.grid
            yield self.sidebar
        yield self.picker
        yield self.streaming_bar
        yield self.top_rule
        with Horizontal(id="composer-row"):
            yield self.composer_sigil
            yield self.composer
        yield self.bot_rule
        yield self.status_bar

    def capabilities_for(self, account_key: str | None) -> tuple[str, ...] | None:
        if not account_key:
            return None
        return self._accounts_cache.get(account_key)

    async def on_mount(self) -> None:
        self._apply_stylesheet()
        await self._refresh_accounts_cache()
        restored = await self._restore_session_layout()
        if restored:
            await self._sanitize_restored_panes()
            await self._enforce_workspace_bounds()
        else:
            await self._init_default_pane()
        await self._rebuild_workspace_grid()
        self.sync_ui()
        self.call_after_refresh(self.sync_ui)
        self.composer.focus()
        self._tick_timer = self.set_interval(0.045, self._on_animation_tick)
        self._event_sub = await self.backend.events.subscribe(self._on_backend_event)
        self._spawn_bg(self._startup_catalogs_and_sync())

    async def _safe_sync_chat(self, chat_id: str) -> None:
        with contextlib.suppress(Exception):
            await self.backend.chats.sync_chat(chat_id)

    async def _load_models_catalog(self, account_key: str) -> bool:
        models = await asyncio.wait_for(self.backend.models.list(account_key), timeout=8.0)
        self.completion_cache.set_models(account_key, models)
        if not models:
            return False
        pending = [
            pane
            for pane in self.workspace.panes.values()
            if pane.account_key == account_key and pane.model is None
        ]
        if not pending:
            return False
        accounts = await self.completion_cache.get_accounts(self.backend)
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
                updated = True
        return updated

    async def _load_projects_catalog(self, account_key: str) -> bool:
        projects = await self.backend.projects.list(account_key, sync=False)
        self.completion_cache.set_projects(account_key, projects)
        names = {project.id: project.name for project in projects}
        updated = False
        for pane in self.workspace.panes.values():
            if pane.account_key == account_key and pane.project_id in names:
                name = names[pane.project_id]
                if pane.project_name != name:
                    pane.project_name = name
                    updated = True
        return updated

    async def _load_chats_catalog(self, account_key: str) -> None:
        page = await self.backend.chats.list(account_key, limit=5000, sync=False)
        self.completion_cache.set_chats(account_key, page.items)

    async def _refresh_local_catalog_for(self, account_key: str) -> None:
        """Fill missing catalogs. FlowEvent keeps populated catalogs current."""
        cache = self.completion_cache
        reads = []
        if cache.get_models_cached(account_key) is None:
            reads.append(self._load_models_catalog(account_key))
        if cache.get_projects_cached(account_key) is None:
            reads.append(self._load_projects_catalog(account_key))
        if cache.get_chats_cached(account_key) is None:
            reads.append(self._load_chats_catalog(account_key))
        if reads:
            results = await asyncio.gather(*reads, return_exceptions=True)
            if any(result is True for result in results):
                self.sync_ui()

    async def _startup_catalogs_and_sync(self) -> None:
        """Warm memory from SQLite immediately, then run diff-sync concurrently in background."""
        try:
            accounts = await self.completion_cache.get_accounts(self.backend)
        except Exception:
            accounts = ()
        enabled = [a for a in accounts if a.enabled]
        await asyncio.gather(
            self.completion_cache.get_browser_profiles(self.backend),
            *(self._refresh_local_catalog_for(a.key) for a in enabled),
            return_exceptions=True,
        )
        self._spawn_bg(self._check_update_on_startup())
        await self.run_background_sync(account_key=None, notify=False)

    async def _check_update_on_startup(self) -> None:
        if self.is_headless or os.environ.get("SIOPECHAT_NO_UPDATE_CHECK") == "1":
            return
        with contextlib.suppress(Exception):
            info = await self.backend.updater.check_update("siopechat", current_version=__version__)
            if info.update_available and info.latest_version:
                self.notify_toast(f"Update available: v{info.latest_version} — run /update")

    def run_background_sync_now(
        self,
        *,
        account_key: str | None = None,
        chat_id: str | None = None,
        notify: bool = False,
    ) -> asyncio.Task[None]:
        """Schedule non-blocking concurrent background sync and return its task."""
        task = self._spawn_bg(
            self.run_background_sync(account_key=account_key, chat_id=chat_id, notify=notify)
        )
        self._sync_bg_task = task
        return task

    async def run_background_sync(
        self,
        *,
        account_key: str | None = None,
        chat_id: str | None = None,
        notify: bool = False,
    ) -> None:
        """Sync providers (and optional active chat) in background without blocking UI."""
        any_changed = False
        try:
            if account_key is not None:
                res = await self.backend.sync_account(account_key)
                any_changed = any(bool(v) for v in res.values())
                await self._refresh_local_catalog_for(account_key)
            else:
                all_res = await self.backend.sync_all()
                any_changed = any(bool(v) for acc_res in all_res.values() for v in acc_res.values())
                await asyncio.gather(
                    *(self._refresh_local_catalog_for(k) for k in all_res),
                    return_exceptions=True,
                )
            if chat_id:
                pane = self._pane_for_chat(chat_id)
                if pane is None or not pane.temporary:
                    try:
                        chat_changed = await self.backend.chats.sync_chat(chat_id)
                        any_changed = any_changed or bool(chat_changed)
                    except Exception:
                        pass
        except Exception as exc:
            if notify:
                self.notify_toast(f"Sync failed: {exc}")
            return
        if notify:
            self.notify_toast(
                "Sync complete (updated)." if any_changed else "Sync complete (up to date)."
            )

    def run_chat_sync_now(self, chat_id: str, *, notify: bool = True) -> asyncio.Task[None]:
        """Synchronize a single active chat in background without blocking UI."""

        async def _job() -> None:
            try:
                changed = await self.backend.chats.sync_chat(chat_id)
            except Exception as exc:
                if notify:
                    self.notify_toast(f"Chat sync failed: {exc}")
                return
            if notify:
                self.notify_toast(
                    "Chat sync complete (updated)."
                    if changed
                    else "Chat sync complete (up to date)."
                )

        return self._spawn_bg(_job())

    async def _refresh_open_ac_picker(self) -> None:
        if self.picker.model is None or self.picker.model.mode != "ac_arg":
            return
        text = self.composer.text
        if not text.strip():
            return
        slash_model = await build_slash_picker(self, text, self.composer.cursor_index())
        if (
            slash_model is not None
            and self.picker.model is not None
            and self.picker.model.mode == "ac_arg"
        ):
            self.picker.show_model(slash_model)

    async def _refresh_projects_card(self) -> bool:
        focused = self.workspace.focused
        card = focused.ephemeral_card
        if card is None or card.title != "Projects":
            return False
        projects = await self.completion_cache.get_all_projects(
            self.backend, prefer_account=focused.account_key
        )
        chats = await self.completion_cache.get_all_chats(
            self.backend, limit_per_account=5000, prefer_account=focused.account_key
        )
        if self.workspace.focused is not focused or focused.ephemeral_card is not card:
            return False
        focused.ephemeral_card = EphemeralCard(
            title=card.title, body=format_projects_card(self, projects, chats), kind="help"
        )
        return True

    async def _on_backend_event(self, envelope: Any) -> None:
        ev = getattr(envelope, "event", envelope)
        etype = getattr(ev, "event_type", "")
        acc_key = getattr(ev, "account_key", None)

        if etype == EventNames.MODELS_REFRESHED and acc_key:
            with contextlib.suppress(Exception):
                if await self._load_models_catalog(acc_key):
                    self.sync_ui()
            if self.picker.model is not None:
                focused = self.workspace.focused
                if self.picker.model.mode == "model" and (
                    not focused.messages or focused.account_key == acc_key
                ):
                    await self.open_model_picker()
                elif self.picker.model.mode == "effort" and focused.account_key == acc_key:
                    await self.open_effort_picker()
                elif self.picker.model.mode == "ac_arg":
                    await self._refresh_open_ac_picker()
            return

        if etype == EventNames.PROJECT_UPDATED and acc_key:
            with contextlib.suppress(Exception):
                pane_updated = await self._load_projects_catalog(acc_key)
                if (getattr(ev, "data", {}) or {}).get("action") != "synced":
                    await self._load_chats_catalog(acc_key)
                card_updated = await self._refresh_projects_card()
                if pane_updated or card_updated:
                    self.sync_ui()
                if self.picker.model is not None and self.picker.model.mode == "ac_arg":
                    await self._refresh_open_ac_picker()
            return

        if etype in {
            EventNames.CHAT_SYNCED,
            EventNames.CHAT_CREATED,
            EventNames.CHAT_UPDATED,
            EventNames.CHAT_DELETED,
        }:
            if acc_key:
                with contextlib.suppress(Exception):
                    await self._load_chats_catalog(acc_key)
                    if await self._refresh_projects_card():
                        self.sync_ui()
                if self.picker.model is not None and self.picker.model.mode == "ac_arg":
                    await self._refresh_open_ac_picker()
            cid = getattr(ev, "chat_id", None)
            if cid:
                target = self._pane_for_chat(cid)
                if target is not None:
                    if etype == EventNames.CHAT_DELETED:
                        target.chat_id = None
                        target.chat_title = ""
                        target.messages.clear()
                        self.sync_ui()
                        return
                    data = getattr(ev, "data", {}) or {}
                    if etype == EventNames.CHAT_SYNCED and target.loading_source is not None:
                        return  # The active open will read the merged window.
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
                                win = await self.backend.chats.open(
                                    cid, local_only=True, auto_prepare=False
                                )
                                summary = win.chat
                            else:
                                summary = await self.backend.chats.get_summary(cid)
                            if self._pane_for_chat(cid) is not target:
                                return
                            proj_name = target.project_name
                            if summary.project_id and target.account_key:
                                projs = self.completion_cache.get_projects_cached(
                                    target.account_key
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
                                        and user_ordinals.get(m.text, -1) < m.ordinal
                                    ]
                                prefix = [
                                    msg
                                    for msg in target.messages
                                    if win.oldest_ordinal is not None
                                    and msg.ordinal < win.oldest_ordinal
                                ]
                                target.messages = [*prefix, *win.messages, *pending_tail]
                                if not prefix:
                                    target.has_older = win.has_older
                                    target.oldest_ordinal = win.oldest_ordinal
                            self.sync_ui(pane_id=target.pane_id)

    async def _sanitize_restored_panes(self) -> None:
        """Reset any restored pane whose account_key was removed before startup."""
        accounts = await self.backend.accounts.list()
        cfg = self.backend.settings.get()
        fallback = next((a for a in accounts if a.key == cfg.default_account_key), None)
        if fallback is None and accounts:
            fallback = accounts[0]
        valid_keys = {a.key for a in accounts}
        for p in self.workspace.panes.values():
            if p.account_key and p.account_key not in valid_keys:
                p.chat_id = None
                p.chat_title = ""
                p.messages.clear()
                p.account_key = fallback.key if fallback else None
                p.provider = fallback.provider if fallback else ""
                p.model = fallback.default_model if fallback else None
                p.effort = fallback.default_effort if fallback else None

    def _apply_stylesheet(self) -> None:
        tcss = build_tcss(self.app_theme)
        self.stylesheet.add_source(tcss, read_from=("siopechat-theme", "live"))
        self.stylesheet.reparse()
        self.refresh_css(animate=False)
        cols = max(20, self.size.width or 80)
        self._last_cols = cols
        self.top_rule.update("─" * cols)
        self.bot_rule.update("─" * cols)
        self.picker.set_width(cols)

    async def _refresh_accounts_cache(self) -> None:
        accounts = await self.backend.accounts.list()
        self._accounts_cache = {a.key: a.capabilities for a in accounts}
        self.completion_cache.set_accounts(accounts)

    async def _init_default_pane(self) -> None:
        accounts = await self.completion_cache.get_accounts(self.backend, prefer_cache=True)
        pane = self.workspace.focused
        if not accounts:
            return
        cfg = self.backend.settings.get()
        chosen = next((a for a in accounts if a.key == cfg.default_account_key), accounts[0])
        pane.account_key = chosen.key
        pane.provider = chosen.provider
        pane.model = chosen.default_model
        pane.effort = chosen.default_effort
        if pane.model is None and chosen.enabled:
            cached_models = self.completion_cache.get_models_cached(chosen.key)
            if cached_models:
                pane.model = cached_models[0].id
                pane.effort = cached_models[0].default_effort
        if chosen.active_chat_id:
            with contextlib.suppress(Exception):
                await self.load_chat_into_pane(
                    pane.pane_id, chosen.active_chat_id, rebuild_sync=False
                )

    async def _restore_session_layout(self) -> bool:
        snapshot = self.layout_store.load()
        if snapshot is None:
            return False
        raw_root = snapshot.get("root")
        raw_panes = snapshot.get("panes")
        if not isinstance(raw_root, dict) or not isinstance(raw_panes, dict) or not raw_panes:
            return False

        mgr = WorkspaceManager()
        mgr.root = SplitNode.from_dict(raw_root)
        mgr.panes = {}
        max_seq = 1
        for pid, pinfo in raw_panes.items():
            seq = int(pinfo.get("created_seq", 1))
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
        self.workspace = mgr
        if snapshot.get("sidebar_open"):
            self.sidebar.is_open = True
            self.sidebar._current_width = SIDEBAR_TARGET_WIDTH
            self.sidebar.styles.width = SIDEBAR_TARGET_WIDTH
            self.sidebar.add_class("visible")

        for pid, pinfo in raw_panes.items():
            cid = pinfo.get("chat_id")
            if isinstance(cid, str) and cid:
                with contextlib.suppress(Exception):
                    await self.load_chat_into_pane(pid, cid, rebuild_sync=False)
        return True

    async def _rebuild_workspace_grid(
        self, pane_rects: dict[str, tuple[int, int, int, int]] | None = None
    ) -> None:
        if pane_rects is None:
            w, h = self._workspace_dimensions()
            pane_rects = self.workspace.root.compute_rects(0, 0, w, h)
        await self.grid.rebuild(
            self.workspace,
            theme=self.app_theme,
            lang=self.lang,
            mascot=self.mascot,
            show_thinking=self.show_thinking,
            pane_rects=pane_rects,
        )

    def _workspace_dimensions(self) -> tuple[int, int]:
        sb_w = SIDEBAR_TARGET_WIDTH if self.sidebar.is_open else 0
        w = max(1, (self.size.width or 120) - sb_w)
        h = max(1, (self.size.height or 40) - 4)
        return w, h

    def _on_animation_tick(self) -> None:
        if not self.screen_stack:
            return
        pane = self.workspace.focused
        any_streaming = any(p.streaming for p in self.workspace.panes.values())
        any_welcome = any(
            not p.messages and p.ephemeral_card is None for p in self.workspace.panes.values()
        )
        if not any_streaming and not any_welcome:
            return
        drained = False
        if any_streaming:
            for p in self.workspace.panes.values():
                if p.streaming and p.drain_pending_stream():
                    drained = True
        self._anim_half_tick = not self._anim_half_tick
        if self._anim_half_tick:
            self._frame_idx = (self._frame_idx + 1) % self.mascot.frame_count
        elif not drained:
            return
        spinner = _SPINNER[self._frame_idx % len(_SPINNER)]
        cols = max(20, self.size.width or 80)
        if pane.streaming and self._anim_half_tick:
            self.streaming_bar.sync_stream(
                pane,
                frame_idx=self._frame_idx,
                spinner=spinner,
                width=cols,
            )
        self.grid.sync_all(
            self.workspace,
            has_accounts=bool(self._accounts_cache),
            frame_idx=self._frame_idx,
            spinner=spinner,
            thinking_key=self._thinking_shortcut(),
            animated_only=True,
            skip_widgets=set(self.screen.selections) if self.screen.selections else None,
        )

    def _thinking_shortcut(self) -> str:
        return self.shortcuts.key_for("details") or self.shortcuts.key_for("thinking") or "ctrl+r"

    def sync_ui(self, *, pane_id: str | None = None) -> None:
        """Update affected chat panes and the focused pane's controls."""
        self.grid.sync_all(
            self.workspace,
            has_accounts=bool(self._accounts_cache),
            frame_idx=self._frame_idx,
            spinner=_SPINNER[self._frame_idx % len(_SPINNER)],
            thinking_key=self._thinking_shortcut(),
            pane_id=pane_id,
        )
        if pane_id is None or pane_id == self.workspace.focused_id:
            if self.sidebar.is_open:
                self.sidebar.sync_state(self.workspace.focused)
            self._sync_chrome_only()

    def notify_toast(self, message: str) -> None:
        self.status_bar.set_toast(message)
        self.sync_ui()

    async def _apply_chat_model_and_effort(
        self, pane: PaneState, account_key: str, messages: list[MessageRecord]
    ) -> None:
        """Select last response's model/effort, or fall back to account/provider defaults."""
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
            accounts = await self.completion_cache.get_accounts(self.backend)
            account = next((a for a in accounts if a.key == account_key), None)
            if account is not None and account.default_model:
                chosen_model, chosen_effort = account.default_model, account.default_effort

        if chosen_model is None or last is not None:
            models = self.completion_cache.get_models_cached(account_key)
            if not models:
                with contextlib.suppress(Exception):
                    models = await self.completion_cache.get_models(self.backend, account_key)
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
            and self.workspace.panes.get(pane.pane_id) is pane
        ):
            pane.model, pane.effort = chosen_model, chosen_effort

    def _find_cached_chat_summary(self, chat_id: str) -> Any | None:
        for chats in self.completion_cache._chats.values():
            for ch in chats:
                if ch.id == chat_id:
                    return ch
        return None

    async def _precompute_pane_turns_offthread(
        self,
        pane: PaneState,
        messages: list[MessageRecord],
        *,
        override_size: tuple[int, int] | None = None,
        max_turns: int | None = None,
        anchor_override: int | None = None,
    ) -> bool:
        """Render markdown turns in a worker thread; returns True if more uncached turns remain."""
        if not messages:
            return False
        view = self.grid.pane_views.get(pane.pane_id)
        if view is None:
            return False
        if pane.chat_id != view._cache_chat_id:
            view.clear_chat_caches(chat_id=pane.chat_id)
        multi = len(self.workspace.panes) > 1
        if override_size is not None:
            pane_w = max(24, override_size[0])
            pane_h = max(8, override_size[1])
            col_width = max(18, pane_w - 4) if multi else max(20, pane_w - 6)
            left_pad = 1 if multi else max(1, (pane_w - 2 - col_width) // 2)
        else:
            pane_w, pane_h, col_width, left_pad = view.layout_metrics(multi_pane=multi)
        if pane_w <= 0 or pane_h <= 0:
            return False
        tmp = PaneState(pane_id=pane.pane_id, created_seq=pane.created_seq, messages=list(messages))
        turns = tmp.turns()
        if not turns:
            return False
        t_key = self._thinking_shortcut()
        th_label = self.lang.t("thinking")
        ex_hint = self.lang.t("thinking_expand", shortcut=t_key)
        co_hint = self.lang.t("thinking_collapse", shortcut=t_key)
        # Prioritize visible turns around scroll position (or newest turns when at bottom)
        ordered_indices = list(range(len(turns) - 1, -1, -1))
        if anchor_override is not None:
            ordered_indices.sort(key=lambda idx: abs(idx - anchor_override))
        else:
            prev_max = view._scroller.max_scroll_y
            old_y = view._scroller.scroll_y
            if prev_max > 0 and old_y < max(0, prev_max - 3) and view._last_turn_offsets:
                anchor = max(0, bisect_right(view._last_turn_offsets, old_y + 1) - 1)
                ordered_indices.sort(key=lambda idx: abs(idx - anchor))
        uncached_indices: list[int] = []
        for idx in ordered_indices:
            u_msg, ai_msgs = turns[idx]
            key = build_turn_cache_key(
                idx,
                u_msg,
                ai_msgs,
                col_width=col_width,
                left_pad=left_pad,
                theme_name=self.app_theme.name,
                provider=pane.provider,
                selected=pane.selected_turn_index == idx,
                collapse_prompts=pane.collapse_prompts,
                show_thinking=self.show_thinking,
            )
            if key not in view._turn_cache:
                uncached_indices.append(idx)
                if max_turns is not None and len(uncached_indices) > max_turns:
                    break
        if not uncached_indices:
            return False
        has_more = False
        if max_turns is not None and len(uncached_indices) > max_turns:
            uncached_indices = uncached_indices[:max_turns]
            has_more = True
        chat_id = pane.chat_id
        for idx in uncached_indices:
            if pane.chat_id != chat_id or self.grid.pane_views.get(pane.pane_id) is not view:
                return False
            cached = await asyncio.to_thread(
                precompute_turns_for_pane,
                turns,
                col_width=col_width,
                left_pad=left_pad,
                theme=self.app_theme,
                provider=pane.provider,
                collapse_prompts=pane.collapse_prompts,
                show_thinking=self.show_thinking,
                thinking_label=th_label,
                expand_hint=ex_hint,
                collapse_hint=co_hint,
                indices=[idx],
                selected_turn_index=pane.selected_turn_index,
            )
            if pane.chat_id != chat_id or self.grid.pane_views.get(pane.pane_id) is not view:
                return False
            view._turn_cache.update(cached)
            view.invalidate_body()
        return has_more

    async def _finish_deferred_precompute(
        self,
        pane_sizes: list[tuple[PaneState, tuple[int, int]]],
        *,
        max_turns: int | None = 8,
    ) -> None:
        """Precompute a small buffer of turns around viewport, leaving distant turns lazy."""
        try:
            for p, size in pane_sizes:
                if p.pane_id not in self.workspace.panes or not p.messages:
                    continue
                has_more = await self._precompute_pane_turns_offthread(
                    p, p.messages, override_size=size, max_turns=max_turns
                )
                view = self.grid.pane_views.get(p.pane_id)
                if view is not None:
                    view._defer_uncached_turns = has_more
            self.sync_ui()
        except asyncio.CancelledError:
            return

    def schedule_visible_turns_upgrade(self, pane_id: str, anchor: int) -> None:
        """Lazily render a small window of turns around `anchor` when user scrolls there."""
        prev = self._scroll_upgrade_tasks.get(pane_id)
        if prev is not None and not prev.done():
            return

        async def _upgrade() -> None:
            try:
                await asyncio.sleep(0.03)
                pane = self.workspace.panes.get(pane_id)
                if pane is None or not pane.messages:
                    return
                has_more = await self._precompute_pane_turns_offthread(
                    pane, pane.messages, max_turns=6, anchor_override=anchor
                )
                view = self.grid.pane_views.get(pane_id)
                if view is not None and not has_more:
                    view._defer_uncached_turns = False
                self.sync_ui()
            except asyncio.CancelledError:
                return

        self._scroll_upgrade_tasks[pane_id] = self._spawn_bg(_upgrade())

    async def _apply_loaded_window(self, pane: PaneState, chat_id: str, window: Any) -> None:
        msgs = list(window.messages)
        has_more = await self._precompute_pane_turns_offthread(pane, msgs, max_turns=2)
        if pane.pane_id not in self.workspace.panes or pane.chat_id != chat_id:
            return
        view = self.grid.pane_views.get(pane.pane_id)
        if has_more and view is not None:
            view._defer_uncached_turns = True
        pane.messages = msgs
        pane.has_older = window.has_older
        pane.oldest_ordinal = window.oldest_ordinal
        pane.apply_summary(window.chat, project_name=pane.project_name)
        pane.loading_source = None
        self.sync_ui(pane_id=pane.pane_id)
        self.backend.chats.schedule_prepare(chat_id)
        if has_more:
            w, h = self._workspace_dimensions()
            rects = self.workspace.root.compute_rects(0, 0, w, h)
            size = (
                (rects[pane.pane_id][2], rects[pane.pane_id][3])
                if pane.pane_id in rects
                else (w, h)
            )

            self._spawn_bg(self._finish_deferred_precompute([(pane, size)]))
        await self._apply_chat_model_and_effort(pane, window.chat.account_key, msgs)
        if pane.chat_id == chat_id and self.workspace.focused is pane:
            self._sync_chrome_only()

    async def _open_chat_pipeline(
        self, pane: PaneState, chat_id: str, old_chat_id: str | None
    ) -> None:
        """Load SQLite messages first, then fetch remote in background if empty — never freezing UI."""
        try:
            # Yield once so Textual immediately paints the switched pane + DB loading indicator
            await asyncio.sleep(0)
            if pane.pane_id not in self.workspace.panes or pane.chat_id != chat_id:
                return
            if (
                old_chat_id
                and old_chat_id != chat_id
                and not self.streams.is_streaming(old_chat_id)
            ):
                await self.backend.chats.evict(old_chat_id)

            window = await self.backend.chats.open(chat_id, local_only=True, auto_prepare=False)
            if pane.pane_id not in self.workspace.panes or pane.chat_id != chat_id:
                return

            if window.messages or window.chat.temporary or not window.chat.remote_id:
                await self._apply_loaded_window(pane, chat_id, window)
                if not window.chat.temporary:
                    self._spawn_bg(self._safe_sync_chat(chat_id))
                return

            pane.loading_source = "remote"
            self.sync_ui()
            await asyncio.sleep(0)
            await self.backend.chats.sync_chat(chat_id)
            window = await self.backend.chats.open(chat_id, local_only=True, auto_prepare=False)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if pane.chat_id == chat_id:
                pane.loading_source = None
                self.sync_ui()
                self.notify_toast(f"Error: {exc}")
            return

        if pane.pane_id not in self.workspace.panes or pane.chat_id != chat_id:
            return
        await self._apply_loaded_window(pane, chat_id, window)

    async def load_chat_into_pane(
        self,
        pane_id: str,
        chat_id: str,
        *,
        rebuild_sync: bool = True,
    ) -> None:
        """Switch pane immediately with loading indicator; load SQLite/remote asynchronously."""
        existing_pane = self.workspace.find_pane_for_chat(chat_id)
        if existing_pane is not None and existing_pane != pane_id:
            self.workspace.focused_id = existing_pane
            self.notify_toast(self.lang.t("toast_duplicate_chat"))
            return

        pane = self.workspace.panes[pane_id]
        old_chat_id = pane.chat_id
        if pane.loading_task is not None and not pane.loading_task.done():
            pane.loading_task.cancel()
        pane.loading_task = None

        summary = self._find_cached_chat_summary(chat_id)
        if summary is None:
            summary = await self.backend.chats.get_summary(chat_id)
        proj_name: str | None = None
        if summary.project_id:
            cached_projs = self.completion_cache.get_projects_cached(summary.account_key)
            if not cached_projs:
                cached_projs = await self.backend.projects.list(summary.account_key, sync=False)
            for p in cached_projs:
                if p.id == summary.project_id:
                    proj_name = p.name
                    break

        if pane.account_key != summary.account_key:
            pane.model, pane.effort = None, None
        pane.apply_summary(summary, project_name=proj_name)
        pane.messages = []
        pane.has_older = False
        pane.oldest_ordinal = None
        pane.selected_turn_index = None
        pane.pending_action = None
        pane.pending_action_arg = ""
        pane.editing_ai_msg_id = None
        pane.editing_turn_index = None
        pane.ephemeral_card = None
        pane.loading_source = "db"
        if rebuild_sync:
            self.sync_ui()

        pane.loading_task = self._spawn_bg(self._open_chat_pipeline(pane, chat_id, old_chat_id))

    async def _rebuild_panes_with_rects(self, rects: dict[str, tuple[int, int, int, int]]) -> None:
        """Atomically rebuild grid immediately and precompute resized turns in background."""
        if self._deferred_precompute_task is not None and not self._deferred_precompute_task.done():
            self._deferred_precompute_task.cancel()
            self._deferred_precompute_task = None
        deferred: list[tuple[PaneState, tuple[int, int]]] = []
        for p in list(self.workspace.panes.values()):
            if p.messages and p.pane_id in rects:
                _, _, rw, rh = rects[p.pane_id]
                view = self.grid.pane_views.get(p.pane_id)
                if view is not None and view._last_turn_lines:
                    view._defer_uncached_turns = True
                    deferred.append((p, (rw, rh)))
                else:
                    has_more = await self._precompute_pane_turns_offthread(
                        p, p.messages, override_size=(rw, rh), max_turns=1
                    )
                    if has_more:
                        if view is not None:
                            view._defer_uncached_turns = True
                        deferred.append((p, (rw, rh)))
        with self.batch_update():
            await self._rebuild_workspace_grid(pane_rects=rects)
            self.sync_ui()
        if deferred:
            self._deferred_precompute_task = self._spawn_bg(
                self._finish_deferred_precompute(deferred)
            )

    async def split_focused(self, direction: Literal["h", "v"]) -> None:
        async with self._layout_lock:
            w, h = self._workspace_dimensions()
            new_pane, err = self.workspace.split(direction, w, h)
            if new_pane is None:
                self.notify_toast(self.lang.t("toast_min_size") if "minimum" in err else err)
                return
            rects = self.workspace.root.compute_rects(0, 0, w, h)
            await self._rebuild_panes_with_rects(rects)

    async def close_focused_pane(self) -> None:
        async with self._layout_lock:
            cur_id = self.workspace.focused_id
            removed = self.workspace.close_pane(cur_id)
            if removed is None:
                self.notify_toast("Cannot close the last pane.")
                return
            if removed.loading_task is not None and not removed.loading_task.done():
                removed.loading_task.cancel()
            if removed.chat_id and not self.streams.is_streaming(removed.chat_id):
                await self.backend.chats.evict(removed.chat_id)
            w, h = self._workspace_dimensions()
            rects = self.workspace.root.compute_rects(0, 0, w, h)
            await self._rebuild_panes_with_rects(rects)

    async def _resync_panes_offthread(self, *, wait_layout: bool = True) -> None:
        """Optionally wait one layout frame for final widget widths, precompute visible turns, then sync."""
        if wait_layout:
            await asyncio.sleep(0.01)
        if self._deferred_precompute_task is not None and not self._deferred_precompute_task.done():
            self._deferred_precompute_task.cancel()
            self._deferred_precompute_task = None
        w, h = self._workspace_dimensions()
        rects = self.workspace.root.compute_rects(0, 0, w, h)
        deferred: list[tuple[PaneState, tuple[int, int]]] = []
        for p in list(self.workspace.panes.values()):
            if not p.messages:
                continue
            has_more = await self._precompute_pane_turns_offthread(p, p.messages, max_turns=2)
            if has_more:
                view = self.grid.pane_views.get(p.pane_id)
                if view is not None:
                    view._defer_uncached_turns = True
                size = (rects[p.pane_id][2], rects[p.pane_id][3]) if p.pane_id in rects else (w, h)
                deferred.append((p, size))
        self.sync_ui()
        if deferred:
            self._deferred_precompute_task = self._spawn_bg(
                self._finish_deferred_precompute(deferred)
            )

    def _sync_chrome_only(self) -> None:
        """Update rules, picker width, streaming bar, and status bar in <1ms without re-wrapping."""
        pane = self.workspace.focused
        spinner = _SPINNER[self._frame_idx % len(_SPINNER)]
        cols = max(20, self.size.width or 80)
        if cols != self._last_cols:
            self._last_cols = cols
            self.top_rule.update("─" * cols)
            self.bot_rule.update("─" * cols)
            self.picker.set_width(cols)
        self.top_rule.set_class(pane.streaming or self.picker.model is not None, "focused")
        self.streaming_bar.sync_stream(
            pane,
            frame_idx=self._frame_idx,
            spinner=spinner,
            width=cols,
        )
        ids = self.workspace.pane_ids()
        focused_pos = (ids.index(pane.pane_id) + 1) if pane.pane_id in ids else 1
        self.status_bar.sync_status(
            pane,
            pane_count=len(ids),
            focused_idx=focused_pos,
            width=cols,
            chord_prefix=self._chord_prefix,
        )

    async def on_resize(self, event: events.Resize) -> None:
        del event
        self._sync_chrome_only()
        if self._resize_task is not None and not self._resize_task.done():
            self._resize_task.cancel()

        async def _debounced_resize() -> None:
            try:
                await asyncio.sleep(0.05)
                await self._enforce_workspace_bounds()
                await self._resync_panes_offthread()
            except asyncio.CancelledError:
                return

        self._resize_task = self._spawn_bg(_debounced_resize())

    async def _enforce_workspace_bounds(self) -> None:
        w, h = self._workspace_dimensions()
        closed = self.workspace.enforce_bounds(w, h)
        if closed:
            for removed in closed:
                if removed.chat_id and not self.streams.is_streaming(removed.chat_id):
                    await self.backend.chats.evict(removed.chat_id)
            await self._rebuild_workspace_grid()
            self.notify_toast(self.lang.t("toast_evicted_hint"))

    async def on_chat_pane_view_pane_clicked(self, event: ChatPaneView.PaneClicked) -> None:
        if self.screen.get_selected_text():
            return
        if event.pane_id in self.workspace.panes:
            if self.workspace.focused_id != event.pane_id:
                self.workspace.focused_id = event.pane_id
                self.sync_ui()
            self.composer.focus()

    def _cancel_picker_task(self) -> None:
        if self._picker_task is not None and not self._picker_task.done():
            self._picker_task.cancel()
        self._picker_task = None

    async def on_composer_widget_input_changed(self, event: ComposerWidget.InputChanged) -> None:
        self._input_seq += 1
        seq = self._input_seq
        self._cancel_picker_task()

        if not event.text.strip():
            self._dismissed_ac_text = None
            if self.picker.model is not None and self.picker.model.mode.startswith("ac_"):
                self.picker.show_model(None)
            return
        if self._dismissed_ac_text is not None:
            if event.text == self._dismissed_ac_text:
                return
            self._dismissed_ac_text = None

        # Never await backend I/O inside Textual's InputChanged handler so typing stays 0ms instant!
        self._picker_task = self._spawn_bg(
            self._refresh_picker_for_input(seq, event.text, event.cursor_index)
        )

    async def _refresh_picker_for_input(self, seq: int, text: str, cursor_index: int) -> None:
        try:
            # Instantaneous 0ms completion for `/` commands and trigger characters
            if not text.startswith("/") and not text[:cursor_index].endswith((" ", ":", "@", "/")):
                await asyncio.sleep(0.045)
            if (
                seq != self._input_seq
                or self.composer.text != text
                or not self.composer.text.strip()
            ):
                return
            slash_model = await build_slash_picker(self, text, cursor_index)
            if (
                seq != self._input_seq
                or self.composer.text != text
                or not self.composer.text.strip()
            ):
                return
            if slash_model is not None:
                self.picker.show_model(slash_model)
                return
            at_model = await build_at_picker(self, text, cursor_index)
            if (
                seq != self._input_seq
                or self.composer.text != text
                or not self.composer.text.strip()
            ):
                return
            if at_model is not None:
                self.picker.show_model(at_model)
                return
            if self.picker.model is not None and self.picker.model.mode.startswith("ac_"):
                self.picker.show_model(None)
        except asyncio.CancelledError:
            return

    def _clear_composer_after_command_accept(self) -> None:
        self._input_seq += 1
        self._cancel_picker_task()
        self._dismissed_ac_text = None
        self.composer.load_text("")
        self.composer.accepted_tag_raws.clear()
        self.composer.styles.height = 1
        self.picker.show_model(None)

    def _handle_picker_key(self, key: str) -> bool:
        model = self.picker.model
        if model is None:
            return False
        if key == "escape":
            self._input_seq += 1
            self._cancel_picker_task()
            if model.mode.startswith("ac_"):
                self._dismissed_ac_text = self.composer.text
            self.picker.show_model(None)
            return True
        if key == "up":
            self.picker.move(-1)
            return True
        if key == "down":
            self.picker.move(1)
            return True
        if key in {"tab", "enter"}:
            # In live typing autocomplete (`ac_*`), Enter submits typed text as-is unless user
            # explicitly navigated the dropdown with Up/Down; Tab always completes.
            if key == "enter" and model.mode.startswith("ac_") and not model.user_navigated:
                self.picker.show_model(None)
                return False
            opt = self.picker.current()
            if opt is None:
                return False
            if opt.disabled:
                self.notify_toast(self.lang.t("shortcut_locked_toast"))
                return True
            if model.on_accept is not None:
                res = model.on_accept(opt)
                if asyncio.iscoroutine(res):
                    self._spawn_bg(res)
                return True
            if model.replace_span is not None and opt.payload is not None:
                start, end = model.replace_span
                raw_payload = str(opt.payload)

                if key == "enter" and model.mode == "ac_slash" and raw_payload.startswith("/"):
                    cmd_name = raw_payload[1:].split()[0].lower()
                    cmd_def = COMMAND_BY_NAME.get(cmd_name)
                    if cmd_def is not None and not cmd_def.requires_args:
                        self.composer.record_history(f"/{cmd_def.name}")
                        self._clear_composer_after_command_accept()
                        self._spawn_bg(execute_command(self, f"/{cmd_def.name}"))
                        return True
                    self.composer.accept_completion(start, end, f"{raw_payload} ", is_tag=False)
                    self.picker.show_model(None)
                    return True

                if (
                    key == "enter"
                    and model.mode == "ac_arg"
                    and should_auto_execute_arg_payload(raw_payload, opt_id=opt.id)
                ):
                    self.composer.record_history(raw_payload)
                    self._clear_composer_after_command_accept()
                    self._spawn_bg(execute_command(self, raw_payload))
                    return True

                insertion = raw_payload
                should_add_space = (
                    not insertion.endswith((":", "@", "/"))
                    and not model.is_tag
                    and opt.id != "__default_browser__"
                )
                if should_add_space:
                    insertion += " "
                self.composer.accept_completion(
                    start,
                    end,
                    insertion,
                    is_tag=model.is_tag,
                    tag_raw=raw_payload
                    if model.is_tag and not raw_payload.endswith((":", "@"))
                    else None,
                )
                return True
        return False

    def _move_turn_selection_via_arrows(self, delta: int) -> bool:
        pane = self.workspace.focused
        turns = pane.turns()
        if pane.selected_turn_index is None or not turns:
            return False
        pane.selected_turn_index = (pane.selected_turn_index + delta) % len(turns)
        self.sync_ui()
        return True

    def _dispatch_bound_action_sync_or_async(self, bound: str) -> None:
        if bound.startswith("effort_index:"):
            idx = int(bound.split(":", 1)[1])
            self._spawn_bg(self._step_effort(index=idx))
            return
        if bound == "effort_cycle_prev":
            self._spawn_bg(self._step_effort(cycle=True, delta=-1))
            return
        if bound == "effort_cycle":
            self._spawn_bg(self._step_effort(cycle=True, delta=1))
            return
        if bound.startswith("pane_index:"):
            idx = int(bound.split(":", 1)[1])
            if self.workspace.focus_index(idx):
                self.sync_ui()
            return
        if bound.startswith("pane_dir:"):
            d = bound.split(":", 1)[1]
            w, h = self._workspace_dimensions()
            if self.workspace.focus_direction(d, w, h):  # type: ignore[arg-type]
                self.sync_ui()
            return
        if bound in {"pane_next", "pane_prev"}:
            if self.workspace.focus_cycle(1 if bound == "pane_next" else -1):
                self.sync_ui()
            return
        if bound in {"scroll_page_up", "scroll_page_down"}:
            view = self.grid.pane_views.get(self.workspace.focused_id)
            if view is not None:
                if bound == "scroll_page_up":
                    view.scroll_page_up(animate=False)
                else:
                    view.scroll_page_down(animate=False)
            return
        cmd_def = COMMAND_BY_NAME.get(bound)
        if cmd_def is not None and cmd_def.requires_args:
            prefill = f"/{cmd_def.name} "
            self.composer.load_text(prefill)
            self.composer.set_cursor_from_offset(len(prefill))
            self.composer.focus()
            return
        self._spawn_bg(execute_command(self, f"/{bound}"))

    def _dispatch_bound_shortcut_from_composer(self, key: str) -> bool:
        nk = normalize_key(key)
        if self._chord_prefix is not None:
            prefix = self._chord_prefix
            self._chord_prefix = None
            if nk == "escape":
                self._sync_chrome_only()
                return True
            combo = normalize_key(f"{prefix} {nk}")
            if combo:
                locked = locked_action_for_key(combo)
                if locked is not None:
                    self._sync_chrome_only()
                    self._dispatch_bound_action_sync_or_async(locked)
                    return True
                bound = self.shortcuts.action_for_key(combo)
                if bound is not None:
                    self._sync_chrome_only()
                    self._dispatch_bound_action_sync_or_async(bound)
                    return True
            self.notify_toast(f"Unbound: {prefix} {nk}")
            return True

        if nk == CHORD_PREFIX:
            self._chord_prefix = CHORD_PREFIX
            self._sync_chrome_only()
            return True

        bound = locked_action_for_key(nk)
        if bound is not None and bound not in {
            "system_copy",
            "system_paste",
            "system_select_all",
            "quit",
            "system_escape",
        }:
            self._dispatch_bound_action_sync_or_async(bound)
            return True
        bound = self.shortcuts.action_for_key(nk)
        if bound is None:
            return False
        self._dispatch_bound_action_sync_or_async(bound)
        return True

    async def _step_effort(
        self, *, index: int | None = None, delta: int = 0, cycle: bool = False
    ) -> None:
        pane = self.workspace.focused
        if not pane.account_key:
            return
        models = await self.completion_cache.get_models(
            self.backend, pane.account_key, prefer_cache=False
        )
        current = next((m for m in models if m.id == pane.model), models[0] if models else None)
        if current is None or not current.efforts:
            self.notify_toast("Active model has no effort levels.")
            return
        ordered = sorted(current.efforts, key=lambda e: (e.rank, e.id))
        cur_idx = next((i for i, e in enumerate(ordered) if e.id == pane.effort), 0)
        if index is not None:
            target_idx = index - 1
            if not (0 <= target_idx < len(ordered)):
                self.notify_toast(
                    f"Effort #{index} unavailable ({current.id} has {len(ordered)} level(s))."
                )
                return
        elif cycle:
            target_idx = (cur_idx + (delta or 1)) % len(ordered)
        else:
            target_idx = max(0, min(len(ordered) - 1, cur_idx + delta))
        chosen = ordered[target_idx]
        if chosen.id == pane.effort:
            return
        pane.effort = chosen.id
        await self.backend.accounts.set_preferences(pane.account_key, default_effort=pane.effort)
        self.sync_ui()

    def _cycle_turn_selection_via_tab(self, forward: bool) -> bool:
        pane = self.workspace.focused
        if self.composer.text and pane.selected_turn_index is None:
            return False
        turns = pane.turns()
        if not turns:
            return False
        if pane.selected_turn_index is None:
            pane.selected_turn_index = 0 if forward else len(turns) - 1
        else:
            pane.selected_turn_index = (pane.selected_turn_index + (1 if forward else -1)) % len(
                turns
            )
        self.sync_ui()
        return True

    @staticmethod
    def _clipboard_command() -> tuple[list[str], str] | None:
        if sys.platform == "darwin":
            if shutil.which("pbcopy"):
                return (["pbcopy"], "utf-8")
            return None
        if sys.platform == "win32":
            ps = shutil.which("pwsh") or shutil.which("powershell")
            if ps:
                return (
                    [
                        ps,
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
                        "[Console]::In.ReadToEnd() | Set-Clipboard",
                    ],
                    "utf-8",
                )
            if shutil.which("clip"):
                return (["clip"], "utf-16")
            return None
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
            return (["wl-copy"], "utf-8")
        if os.environ.get("DISPLAY"):
            if shutil.which("xclip"):
                return (["xclip", "-selection", "clipboard"], "utf-8")
            if shutil.which("xsel"):
                return (["xsel", "--clipboard", "--input"], "utf-8")
        return None

    def copy_to_clipboard(self, text: str) -> None:
        super().copy_to_clipboard(text)
        if self.is_headless or not text:
            return
        resolved = self._clipboard_command()
        if resolved is None:
            return
        cmd, encoding = resolved
        with contextlib.suppress(OSError):
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if proc.stdin is not None:
                proc.stdin.write(text.encode(encoding))
                proc.stdin.close()

    def _handle_copy_key(self) -> None:
        screen_sel = self.screen.get_selected_text()
        if screen_sel:
            cleaned = "\n".join(ln.rstrip() for ln in screen_sel.splitlines())
            self.copy_to_clipboard(cleaned)
            self.screen.clear_selection()
            self.notify_toast(self.lang.t("toast_copied", what="selection"))
            return
        if self.composer.has_focus and self.composer.selected_text:
            self.copy_to_clipboard(self.composer.selected_text)
            self.notify_toast(self.lang.t("toast_copied", what="selection"))
            return
        pane = self.workspace.focused
        turns = pane.turns()
        if pane.selected_turn_index is not None and 0 <= pane.selected_turn_index < len(turns):
            _, ai_msgs = turns[pane.selected_turn_index]
            if ai_msgs and ai_msgs[-1].text:
                self.copy_to_clipboard(ai_msgs[-1].text)
                self.notify_toast(self.lang.t("toast_copied", what="response"))

    async def on_composer_widget_submitted(self, event: ComposerWidget.Submitted) -> None:
        if self.streams.is_closed:
            return
        raw_text = event.text
        self.picker.show_model(None)
        pane = self.workspace.focused

        # Any prompt submission clears temporary inline cards automatically
        pane.ephemeral_card = None

        # Clear composer before executing/sending
        atoms = self.composer.current_atoms()
        self.composer.load_text("")
        self.composer.accepted_tag_raws.clear()
        self.composer.styles.height = 1

        stripped = raw_text.strip()
        if stripped:
            self.composer.record_history(stripped)
        if stripped.startswith("/"):
            await execute_command(self, stripped)
            return

        # Empty Enter while pending turn action (/branch, /edit, /retry, /copy) confirms selection
        if not stripped and not pane.pending_attachments:
            if pane.selected_turn_index is not None and pane.pending_action is not None:
                act = pane.pending_action
                arg = pane.pending_action_arg
                pane.pending_action = None
                pane.pending_action_arg = ""
                await apply_turn_action(self, act, arg)
                return
            if pane.editing_ai_msg_id is not None:
                pane.editing_ai_msg_id = None
                pane.editing_turn_index = None
                self.notify_toast(self.lang.t("toast_edit_cancelled"))
            self.sync_ui()
            return

        # Normal prompt submission or edit-mode submission
        expanded = await expand_tags_for_send(
            stripped,
            atoms,
            backend=self.backend,
            account_key=pane.account_key,
            active_chat_id=pane.chat_id,
        )
        if pane.editing_ai_msg_id is not None:
            if pane.streaming:
                await self.cancel_active_stream(pane)
            edit_ai_id = pane.editing_ai_msg_id
            edit_idx = pane.editing_turn_index
            pane.editing_ai_msg_id = None
            pane.editing_turn_index = None
            if edit_idx is not None:
                next_ord = trim_pane_messages_for_turn(pane, edit_idx, keep_user_msg=False)
            else:
                next_ord = (pane.messages[-1].ordinal + 1) if pane.messages else 0
            pane.messages.append(
                MessageRecord(
                    id=f"pending_u_{int(time.time() * 1000)}",
                    chat_id=pane.chat_id or "",
                    ordinal=next_ord,
                    role="user",
                    text=expanded,
                    parts=(PartRecord(id="text_0", kind="text", text=expanded),),
                    model=pane.model,
                    effort=pane.effort,
                )
            )
            self.start_turn_stream(
                pane,
                lambda: self.backend.messages.edit(
                    pane.chat_id or "",
                    edit_ai_id,
                    expanded,
                    model=pane.model,
                    effort=pane.effort,
                ),
            )
            return
        await self._send_prompt(pane, expanded)

    def schedule_precreate_chat(self, pane: PaneState) -> None:
        """Prepare a new/temporary remote chat handle in the background without blocking UI."""
        if pane.pending_create_task is not None and not pane.pending_create_task.done():
            pane.pending_create_task.cancel()
        pane.pending_create_task = None
        if not pane.account_key or pane.chat_id is not None or self.streams.is_closed:
            return
        acc_key = pane.account_key
        is_temp = pane.temporary
        proj_id = pane.project_id
        proj_name = pane.project_name
        title = pane.chat_title or ("Temp Chat" if is_temp else "New Chat")

        async def _precreate() -> None:
            try:
                summary = await self.backend.chats.create(
                    acc_key,
                    title=title,
                    project_id=proj_id,
                    temporary=is_temp,
                )
            except Exception:
                return
            if pane.chat_id is None and pane.account_key == acc_key and pane.temporary == is_temp:
                pane.apply_summary(summary, project_name=proj_name)
                self.sync_ui()

        pane.pending_create_task = self._spawn_bg(_precreate())

    async def _send_prompt(self, pane: PaneState, prompt: str) -> None:
        if not pane.account_key:
            self.notify_toast(self.lang.t("no_accounts_hint"))
            self.sync_ui()
            return

        attachments = list(pane.pending_attachments)
        pane.pending_attachments.clear()
        ordinal = len(pane.messages)
        att_records = tuple(
            UserAttachmentRecord(id=f"pending_att_{idx}", name=p.name, local_path=str(p))
            for idx, p in enumerate(attachments)
        )
        user_msg = MessageRecord(
            id=f"pending_u_{int(time.time() * 1000)}",
            chat_id=pane.chat_id or "",
            ordinal=ordinal,
            role="user",
            text=prompt,
            parts=(PartRecord(id="text_0", kind="text", text=prompt),),
            attachments=att_records,
            model=pane.model,
            effort=pane.effort,
        )
        pane.messages.append(user_msg)

        async def _stream_send() -> Any:
            if pane.chat_id is None:
                pending = pane.pending_create_task
                if pending is not None and not pending.done():
                    with contextlib.suppress(Exception):
                        await pending
                if pane.chat_id is None:
                    summary = await self.backend.chats.create(
                        pane.account_key or "",
                        title=prompt[:40] or "New Chat",
                        project_id=pane.project_id,
                        temporary=pane.temporary,
                    )
                    pane.apply_summary(summary, project_name=pane.project_name)
            async for upd in self.backend.messages.send(
                pane.chat_id or "",
                prompt,
                model=pane.model,
                effort=pane.effort,
                attachments=attachments or None,
                tool=pane.active_tool,
            ):
                yield upd

        self.start_turn_stream(pane, _stream_send)

    def start_turn_stream(self, pane: PaneState, coro_factory: Any) -> None:
        stream_key = pane.chat_id or pane.pane_id
        pane.streaming = True
        pane.clear_live_stream()
        pane.live_tok_s = 0.0
        pane.live_duration = 0.0
        pane.live_spark = []
        self.sync_ui()

        seen_tool_lines: dict[str, str] = {}
        last_ui_sync = 0.0

        async def _on_update(cid: str, upd: StreamUpdate) -> None:
            nonlocal last_ui_sync
            target = self._pane_for_chat(cid)
            if target is None:
                return
            immediate = False
            if upd.kind == "thinking_delta":
                if len(upd.delta) <= 8 and not target.pending_live_thinking:
                    target.live_thinking += upd.delta
                else:
                    target.pending_live_thinking += upd.delta
                    target.drain_pending_stream()
            elif upd.kind == "thinking_replace" and upd.text is not None:
                target.pending_live_thinking = ""
                target.live_thinking = upd.text
            elif upd.kind == "tool":
                line = format_tool_trace_line(
                    str(upd.metadata.get("tool") or "tool"),
                    upd.text or upd.delta,
                    upd.metadata,
                )
                key = upd.part_id or line
                if line and seen_tool_lines.get(key) != line:
                    seen_tool_lines[key] = line
                    if target.pending_live_thinking:
                        target.live_thinking += target.pending_live_thinking
                        target.pending_live_thinking = ""
                    if target.live_thinking and not target.live_thinking.endswith("\n"):
                        target.live_thinking += "\n"
                    target.live_thinking += line
            elif upd.kind == "text_delta":
                if len(upd.delta) <= 8 and not target.pending_live_text:
                    target.live_text += upd.delta
                else:
                    target.pending_live_text += upd.delta
                    target.drain_pending_stream()
            elif upd.kind == "text_replace" and upd.text is not None:
                target.pending_live_text = ""
                target.live_text = upd.text
            elif upd.kind == "thinking_end" and upd.text:
                target.pending_live_thinking = ""
                target.live_thinking = upd.text
                immediate = True
            elif upd.kind == "text_end" and upd.text:
                target.pending_live_text = ""
                target.live_text = upd.text
                immediate = True
            elif upd.kind == "rate_limited":
                self.notify_toast("Rate limited — waiting before retry…")
                immediate = True
            elif upd.kind == "account_paused":
                self.notify_toast("Account paused — verify session via /account-auth.")
                immediate = True
            if upd.tokens_per_second is not None:
                target.live_tok_s = upd.tokens_per_second
            if upd.duration_seconds is not None:
                target.live_duration = upd.duration_seconds
            if "spark" in upd.metadata and isinstance(upd.metadata["spark"], list):
                target.live_spark = list(upd.metadata["spark"])
            if upd.kind == "completed" and upd.message is not None:
                target.flush_pending_stream()
                self._merge_completed_message(target, upd.message)
                immediate = True
            now_t = time.monotonic()
            if immediate or (now_t - last_ui_sync) >= 0.045:
                last_ui_sync = now_t
                self.sync_ui(pane_id=target.pane_id)

        async def _on_done(cid: str, upd: StreamUpdate | None, *, provisional: bool) -> None:
            target = self._pane_for_chat(cid)
            if provisional and upd is not None and upd.message is not None and target is not None:
                # Immediately show finished reply on generation_end before verification tail finishes!
                target.flush_pending_stream()
                target.streaming = False
                self._merge_completed_message(target, upd.message)
                self.sync_ui(pane_id=target.pane_id)
                return
            if not provisional:
                if self.streams.is_streaming(cid):
                    return
                if target is not None:
                    target.streaming = False
                    target.clear_live_stream()
                    self.sync_ui(pane_id=target.pane_id)
                    if not target.temporary and (target.chat_id or cid):
                        self._spawn_bg(self._safe_sync_chat(target.chat_id or cid))
                elif cid:
                    await self.backend.chats.evict(cid)

        async def _on_error(cid: str, exc: Exception) -> None:
            target = self._pane_for_chat(cid)
            if target is not None:
                target.streaming = False
            self.notify_toast(f"Stream error: {exc}")

        self.streams.start_stream(
            stream_key,
            coro_factory,
            on_update=_on_update,
            on_done=_on_done,
            on_error=_on_error,
        )

    async def cancel_active_stream(self, pane: PaneState) -> None:
        """Cancel and await any active stream on `pane` before edit/retry."""
        if not pane.streaming or not pane.chat_id:
            return
        cid = pane.chat_id
        pane.streaming = False
        pane.clear_live_stream()
        with contextlib.suppress(Exception):
            await self.backend.messages.cancel(cid)
        await self.streams.cancel_stream(cid)

    def _pane_for_chat(self, chat_id: str) -> PaneState | None:
        if chat_id in self.workspace.panes:
            return self.workspace.panes[chat_id]
        pid = self.workspace.find_pane_for_chat(chat_id)
        return self.workspace.panes.get(pid) if pid else None

    def _merge_completed_message(self, pane: PaneState, msg: MessageRecord) -> None:
        for i, existing in enumerate(pane.messages):
            if existing.ordinal == msg.ordinal or existing.id == msg.id:
                pane.messages[i] = msg
                return
        pane.messages.append(msg)

    def _handle_escape_stack(self) -> bool:
        pane = self.workspace.focused
        now = time.monotonic()
        if self.picker.model is not None:
            self._handle_picker_key("escape")
            return True
        if pane.ephemeral_card is not None:
            pane.ephemeral_card = None
            self.sync_ui()
            return True
        if pane.editing_ai_msg_id is not None:
            pane.editing_ai_msg_id = None
            pane.editing_turn_index = None
            self.composer.load_text("")
            self.composer.styles.height = 1
            self.sync_ui()
            self.notify_toast(self.lang.t("toast_edit_cancelled"))
            return True
        if pane.pending_action is not None:
            pane.pending_action = None
            pane.pending_action_arg = ""
            self.sync_ui()
            return True
        if pane.selected_turn_index is not None:
            pane.selected_turn_index = None
            self.sync_ui()
            return True
        if pane.streaming and pane.chat_id:
            if now - self._last_esc_t <= 1.2:
                cid = pane.chat_id
                pane.streaming = False
                self._last_esc_t = 0.0
                self._spawn_bg(self.backend.messages.cancel(cid))
                self.notify_toast("Cancelled active stream.")
            else:
                self._last_esc_t = now
                self.notify_toast("Press Esc again to stop stream.")
            return True
        return False

    async def on_key(self, event: events.Key) -> None:
        key = normalize_key(event.key)
        pane = self.workspace.focused

        # Shortcut capture mode intercepts all keys (including Enter to confirm & Esc to retry/close)
        if self._handle_shortcut_capture_key(key):
            event.prevent_default()
            event.stop()
            return

        # Locked Ctrl+Q quits unconditionally
        if key == "ctrl+q":
            event.prevent_default()
            event.stop()
            await self.action_quit()
            return

        # Locked Ctrl+C copies any screen-wide selection, composer selection, or selected response
        if key == "ctrl+c":
            self._handle_copy_key()
            event.prevent_default()
            event.stop()
            return

        # Ensure open inline picker always accepts Up/Down/Tab/Enter even if composer lost focus
        if (
            self.picker.model is not None
            and key in {"up", "down", "tab", "enter"}
            and self._handle_picker_key(key)
        ):
            event.prevent_default()
            event.stop()
            return

        # Priority Esc stack
        if key == "escape":
            event.prevent_default()
            event.stop()
            self._handle_escape_stack()
            return

        # Response selection navigation via Up/Down or Enter confirmation when selection active
        if pane.selected_turn_index is not None and self.picker.model is None:
            turns = pane.turns()
            if key in {"up", "down"} and turns:
                delta = -1 if key == "up" else 1
                pane.selected_turn_index = (pane.selected_turn_index + delta) % len(turns)
                self.sync_ui()
                event.prevent_default()
                event.stop()
                return
            if key == "enter" and pane.pending_action is not None:
                act = pane.pending_action
                arg = pane.pending_action_arg
                pane.pending_action = None
                pane.pending_action_arg = ""
                await apply_turn_action(self, act, arg)
                event.prevent_default()
                event.stop()
                return

        if self._chord_prefix is not None or normalize_key(key) == CHORD_PREFIX:
            event.prevent_default()
            event.stop()
            self._dispatch_bound_shortcut_from_composer(key)
            return

        # Locked system shortcuts (ctrl+pane navigation) + customizable shortcuts
        locked = locked_action_for_key(key)
        if locked is not None and locked not in {
            "system_copy",
            "system_paste",
            "system_select_all",
            "quit",
            "system_escape",
        }:
            event.prevent_default()
            event.stop()
            self._dispatch_bound_action_sync_or_async(locked)
            return

        bound = self.shortcuts.action_for_key(key)
        if bound is not None:
            event.prevent_default()
            event.stop()
            self._dispatch_bound_action_sync_or_async(bound)

    async def action_toggle_sidebar(self) -> None:
        target_open = not self.sidebar.is_open
        if target_open:
            self.sidebar.sync_state(self.workspace.focused)
        self.sidebar.animate_open(target_open)
        if target_open:
            await self._enforce_workspace_bounds()
        self._sync_chrome_only()
        await self._resync_panes_offthread()

    async def action_toggle_thinking(self) -> None:
        self.show_thinking = not self.show_thinking
        for view in self.grid.pane_views.values():
            view._show_thinking = self.show_thinking
        extra = dict(self.backend.settings.get().extra)
        extra["show_thinking"] = self.show_thinking
        await self.backend.settings.update(extra=extra)
        await self._resync_panes_offthread(wait_layout=False)

    async def action_toggle_details(self) -> None:
        """Toggle thinking traces and long-prompt folding together without layout jumps."""
        pane = self.workspace.focused
        new_show = not self.show_thinking
        self.show_thinking = new_show
        pane.collapse_prompts = not new_show
        for view in self.grid.pane_views.values():
            view._show_thinking = new_show
        extra = dict(self.backend.settings.get().extra)
        extra["show_thinking"] = self.show_thinking
        await self.backend.settings.update(extra=extra)
        await self._resync_panes_offthread(wait_layout=False)

    async def set_theme_name(self, name: str) -> None:
        self.app_theme = get_theme(name)
        self._apply_stylesheet()
        self.composer.apply_app_theme(self.app_theme)
        self.sidebar.apply_theme_and_lang(self.app_theme, self.lang)
        self.picker.apply_theme(self.app_theme)
        self.streaming_bar.apply_theme_and_lang(self.app_theme, self.lang)
        self.status_bar.apply_theme_and_lang(self.app_theme, self.lang)
        await self._rebuild_workspace_grid()
        extra = dict(self.backend.settings.get().extra)
        extra["theme"] = name
        await self.backend.settings.update(extra=extra)
        self.picker.show_model(None)
        self.sync_ui()

    async def set_language(self, locale: str) -> None:
        self.lang = load_language(locale)
        self.composer.placeholder = self.lang.t("composer_placeholder")
        self.sidebar.apply_theme_and_lang(self.app_theme, self.lang)
        self.streaming_bar.apply_theme_and_lang(self.app_theme, self.lang)
        self.status_bar.apply_theme_and_lang(self.app_theme, self.lang)
        await self.backend.settings.update(language=locale)
        self.picker.show_model(None)
        await self._rebuild_workspace_grid()
        self.sync_ui()

    async def persist_shortcuts(self) -> None:
        extra = dict(self.backend.settings.get().extra)
        extra["shortcuts"] = self.shortcuts.to_settings_dict()
        await self.backend.settings.update(extra=extra)

    async def open_account_picker(self) -> None:
        accounts = await self.backend.accounts.list()
        if not accounts:
            self.notify_toast(self.lang.t("no_accounts_hint"))
            return
        pane = self.workspace.focused
        self.picker.show_model(
            PickerModel(
                mode="account",
                title="Select Account (/account-add or /account-list)",
                items=[
                    PickerOption(
                        id=a.key,
                        label=a.label or a.key,
                        detail=f"{a.key} · {'enabled' if a.enabled else 'disabled'} · {a.session_state}",
                        provider=a.provider,
                        active=(a.key == pane.account_key),
                        payload=a,
                    )
                    for a in accounts
                ],
                on_accept=self._apply_account_option,
            )
        )

    async def _apply_account_option(self, opt: PickerOption) -> None:
        pane = self.workspace.focused
        acc = opt.payload
        self.picker.show_model(None)
        pane.account_key = acc.key
        pane.provider = acc.provider
        pane.model = acc.default_model
        pane.effort = acc.default_effort
        if pane.model is None and acc.enabled:
            models = await self.completion_cache.get_models(
                self.backend, acc.key, prefer_cache=False
            )
            if models:
                pane.model = models[0].id
                pane.effort = models[0].default_effort
        await self.backend.settings.update(default_account_key=acc.key)
        self.sync_ui()
        self.notify_toast(f"Account: {acc.key}")

    def open_theme_picker(self) -> None:
        self.picker.show_model(
            PickerModel(
                mode="settings_theme",
                title="Theme",
                items=[
                    PickerOption(
                        id=name,
                        label=t.label,
                        active=(name == self.app_theme.name),
                        payload=name,
                    )
                    for name, t in THEMES.items()
                ],
                on_accept=lambda opt: self.set_theme_name(str(opt.payload)),
            )
        )

    def open_language_picker(self) -> None:
        self.picker.show_model(
            PickerModel(
                mode="settings_lang",
                title="Language",
                items=[
                    PickerOption(id=c, label=n, active=(c == self.lang.locale), payload=c)
                    for c, n in (("en", "English"), ("tr", "Türkçe"), ("ru", "Русский"))
                ],
                on_accept=lambda opt: self.set_language(str(opt.payload)),
            )
        )

    def open_settings_picker(self, *, general_only: bool = False) -> None:
        opts = [
            PickerOption(
                id="theme",
                label=self.lang.t("settings_theme"),
                detail=self.app_theme.name,
                payload="theme",
            ),
            PickerOption(
                id="lang",
                label=self.lang.t("settings_language"),
                detail=self.lang.locale,
                payload="lang",
            ),
            PickerOption(
                id="thinking",
                label=self.lang.t("settings_thinking"),
                detail="on" if self.show_thinking else "off",
                payload="thinking",
            ),
        ]
        if not general_only:
            opts.append(
                PickerOption(
                    id="accounts",
                    label=self.lang.t("settings_accounts"),
                    detail=self.lang.t("settings_accounts_detail"),
                    payload="account-list",
                )
            )
            opts.append(
                PickerOption(
                    id="shortcut-edit",
                    label=self.lang.t("settings_shortcuts"),
                    detail=self.lang.t("settings_shortcuts_detail"),
                    payload="shortcut-edit",
                )
            )
        self.picker.show_model(
            PickerModel(
                mode="settings_menu",
                title=(
                    self.lang.t("settings_general_title")
                    if general_only
                    else self.lang.t("settings_title")
                ),
                items=opts,
                on_accept=lambda opt: self._on_settings_option(str(opt.payload)),
            )
        )

    async def _on_settings_option(self, payload: str) -> None:
        self.picker.show_model(None)
        await execute_command(self, f"/{payload}")

    def open_shortcuts_picker(self) -> None:
        all_bindable = sorted(
            (set(COMMAND_BY_NAME.keys()) - {"help", "shortcut"}) | set(EXTRA_BINDABLE_ACTIONS)
        )
        assigned = [a for a in all_bindable if self.shortcuts.key_for(a)]
        unassigned = [a for a in all_bindable if not self.shortcuts.key_for(a)]
        unassigned_lbl = self.lang.t("shortcut_unassigned")
        items = [
            PickerOption(
                id=act,
                label=act if ":" in act or act.startswith("pane_") else f"/{act}",
                detail=(
                    self.lang.cmd(act).desc
                    if act in COMMAND_BY_NAME
                    else self.lang.t(f"shortcut_act_{act}")
                ),
                right_hint=self.shortcuts.key_for(act) or unassigned_lbl,
                active=bool(self.shortcuts.key_for(act)),
                payload=act,
            )
            for act in [*assigned, *unassigned]
        ]
        items.extend(
            PickerOption(
                id=f"locked:{key_label}",
                label=key_label,
                detail=(
                    self.lang.t(f"shortcut_key_{key_label}")
                    if self.lang.t(f"shortcut_key_{key_label}") != f"shortcut_key_{key_label}"
                    else desc
                ),
                right_hint=key_label,
                disabled=True,
            )
            for key_label, desc in LOCKED_KEY_DESCRIPTIONS.items()
        )
        self.picker.show_model(
            PickerModel(
                mode="settings_shortcuts",
                title=self.lang.t("shortcut_picker_title"),
                items=items,
                on_accept=self._on_shortcut_action_selected,
            )
        )

    def _on_shortcut_action_selected(self, opt: PickerOption) -> None:
        self.open_shortcut_capture(str(opt.payload))

    def open_shortcut_capture(self, action: str) -> None:
        self._capture_chord_pending = False
        self._shortcut_capture = {"action": action, "candidate": None}
        self._refresh_shortcut_capture_picker()

    def _refresh_shortcut_capture_picker(self) -> None:
        if self._shortcut_capture is None:
            return
        act = str(self._shortcut_capture["action"])
        cand = self._shortcut_capture.get("candidate")
        label = act if act in EXTRA_BINDABLE_ACTIONS else f"/{act}"
        cur = self.shortcuts.key_for(act) or self.lang.t("shortcut_unassigned")
        if cand:
            q = self.lang.t("shortcut_capture_prompt_cand", label=label, cand=cand)
            opts = [
                PickerOption(
                    id="confirm",
                    label=self.lang.t("shortcut_confirm", cand=cand),
                    kind="yes",
                    payload=cand,
                ),
                PickerOption(
                    id="retry",
                    label=self.lang.t("shortcut_retry"),
                    kind="no",
                    payload=None,
                ),
            ]
        else:
            q = self.lang.t("shortcut_capture_prompt_wait", label=label, cur=cur)
            opts = [
                PickerOption(
                    id="clear",
                    label=self.lang.t("shortcut_clear_existing"),
                    payload="clear",
                ),
            ]
        self.picker.show_model(
            PickerModel(
                mode="shortcut_capture",
                title=self.lang.t("shortcut_capture_title", label=label),
                question=q,
                items=opts,
                on_accept=lambda opt: self._finish_shortcut_capture(opt),
            )
        )

    async def _finish_shortcut_capture(self, opt: PickerOption) -> None:
        if self._shortcut_capture is None:
            return
        act = str(self._shortcut_capture["action"])
        if opt.id == "clear":
            self._shortcut_capture = None
            self.picker.show_model(None)
            self.shortcuts.clear(act)
            await self.persist_shortcuts()
            self.notify_toast(self.lang.t("shortcut_cleared_toast", action=act))
            return
        if opt.id == "retry":
            self._shortcut_capture["candidate"] = None
            self._refresh_shortcut_capture_picker()
            return
        cand = self._shortcut_capture.get("candidate")
        if not cand:
            return
        ok, msg = self.shortcuts.assign(act, cand)
        self._shortcut_capture = None
        self.picker.show_model(None)
        if not ok:
            self.notify_toast(msg)
            return
        await self.persist_shortcuts()
        self.notify_toast(self.lang.t("shortcut_bound_toast", action=act, key=msg))

    def _handle_shortcut_capture_key(self, raw_key: str) -> bool:
        if (
            self._shortcut_capture is None
            or self.picker.model is None
            or self.picker.model.mode != "shortcut_capture"
        ):
            return False
        nk = normalize_key(raw_key)
        if not nk:
            return True
        if nk == "escape":
            self._capture_chord_pending = False
            if self._shortcut_capture.get("candidate"):
                self._shortcut_capture["candidate"] = None
                self._refresh_shortcut_capture_picker()
            else:
                self._shortcut_capture = None
                self.picker.show_model(None)
            return True
        if self._capture_chord_pending:
            self._capture_chord_pending = False
            combo = normalize_key(f"{CHORD_PREFIX} {nk}")
            if not combo:
                self.notify_toast(f"Invalid combo: {CHORD_PREFIX} {nk}")
                return True
            if combo in SYSTEM_LOCKED_KEYS:
                self.notify_toast(self.lang.t("shortcut_reserved_toast", key=combo))
                return True
            conflict = self.shortcuts.conflict_for(str(self._shortcut_capture["action"]), combo)
            if conflict is not None:
                self.notify_toast(
                    self.lang.t("shortcut_conflict_toast", key=combo, existing=conflict)
                )
                return True
            self._shortcut_capture["candidate"] = combo
            self._refresh_shortcut_capture_picker()
            return True
        if nk == CHORD_PREFIX and not self._shortcut_capture.get("candidate"):
            self._capture_chord_pending = True
            self.notify_toast(f"{CHORD_PREFIX} → …")
            return True
        if nk == "enter":
            cand = self._shortcut_capture.get("candidate")
            if cand:
                self._spawn_bg(
                    self._finish_shortcut_capture(
                        PickerOption(id="confirm", label="Confirm", payload=cand)
                    )
                )
            return True
        if nk in {"backspace", "delete"} and not self._shortcut_capture.get("candidate"):
            self._spawn_bg(self._finish_shortcut_capture(PickerOption(id="clear", label="Clear")))
            return True
        if nk in {"up", "down", "tab"}:
            return True
        if nk in SYSTEM_LOCKED_KEYS:
            self.notify_toast(self.lang.t("shortcut_reserved_toast", key=nk))
            return True
        conflict = self.shortcuts.conflict_for(str(self._shortcut_capture["action"]), nk)
        if conflict is not None:
            self.notify_toast(self.lang.t("shortcut_conflict_toast", key=nk, existing=conflict))
            return True
        self._shortcut_capture["candidate"] = nk
        self._refresh_shortcut_capture_picker()
        return True

    async def open_model_picker(self) -> None:
        pane = self.workspace.focused
        pairs = await eligible_models_for_pane(self, pane, prefer_cache=False)
        if not pairs:
            self.notify_toast("Add or enable an account first (/auth or /account-add).")
            return
        multi_acc = len({a.key for a, _ in pairs}) > 1
        self.picker.show_model(
            PickerModel(
                mode="model",
                title="Select Model" if not pane.messages else f"Select Model ({pane.provider})",
                items=[
                    PickerOption(
                        id=f"{acc.key}:{m.id}",
                        label=m.title,
                        detail=f"{m.id} · {acc.label or acc.provider}" if multi_acc else m.id,
                        provider=m.provider,
                        active=(acc.key == pane.account_key and m.id == pane.model),
                        payload=(acc, m),
                    )
                    for acc, m in pairs
                ],
                on_accept=self._apply_model_option,
            )
        )

    async def _apply_model_option(self, opt: PickerOption) -> None:
        pane = self.workspace.focused
        acc, m = opt.payload
        if pane.account_key != acc.key:
            if pane.chat_id and not pane.messages:
                pane.chat_id = None
                pane.chat_title = ""
            pane.account_key = acc.key
            pane.provider = acc.provider
        pane.model = m.id
        pane.effort = m.default_effort
        self.picker.show_model(None)
        await self.backend.accounts.set_preferences(
            acc.key, default_model=m.id, default_effort=m.default_effort
        )
        self.sync_ui()

    async def open_effort_picker(self) -> None:
        pane = self.workspace.focused
        if not pane.account_key:
            return
        models = await self.completion_cache.get_models(
            self.backend, pane.account_key, prefer_cache=True
        )
        current = next((m for m in models if m.id == pane.model), models[0] if models else None)
        if current is None or not current.efforts:
            self.notify_toast("Active model has no effort levels.")
            return
        self.picker.show_model(
            PickerModel(
                mode="effort",
                title=f"Effort ({current.id})",
                items=[
                    PickerOption(
                        id=e.id,
                        label=e.name,
                        detail=e.id,
                        active=(e.id == pane.effort),
                        payload=e.id,
                    )
                    for e in current.efforts
                ],
                on_accept=self._apply_effort_option,
            )
        )

    async def _apply_effort_option(self, opt: PickerOption) -> None:
        pane = self.workspace.focused
        pane.effort = str(opt.payload)
        self.picker.show_model(None)
        if pane.account_key:
            await self.backend.accounts.set_preferences(
                pane.account_key, default_effort=pane.effort
            )
        self.sync_ui()

    def open_search_results_picker(self, query: str, hits: tuple[Any, ...]) -> None:
        self.picker.show_model(
            PickerModel(
                mode="search_results",
                title=f"Search: {query}",
                items=[
                    PickerOption(
                        id=f"{h.kind}:{h.id}",
                        label=f"[{h.kind}] {h.title}",
                        detail=h.snippet,
                        payload=h,
                    )
                    for h in hits
                ],
                on_accept=lambda opt: self._activate_search_hit(opt.payload),
            )
        )

    async def _activate_search_hit(self, hit: Any) -> None:
        self.picker.show_model(None)
        pane = self.workspace.focused
        if hit.kind == "source" and hit.url:
            await confirm_and_open_url(self, hit.url)
            return
        if hit.kind == "artifact":
            if hit.chat_id and hit.chat_id != pane.chat_id:
                await self.load_chat_into_pane(pane.pane_id, hit.chat_id)
            if hit.local_path:
                prev = await self.backend.downloads.read_preview(hit.local_path)
                card_title, card_body, lang_name = format_preview_card_body(prev)
                pane.ephemeral_card = EphemeralCard(
                    title=card_title, body=card_body, kind="preview", language=lang_name
                )
                self.sync_ui()
                return
            await execute_command(self, f"/artifact-open {hit.title}")
            return
        if hit.chat_id:
            await self.load_chat_into_pane(pane.pane_id, hit.chat_id)
            if hit.kind == "message" and hit.message_id:
                for idx, (u, ais) in enumerate(pane.turns()):
                    if (u and u.id == hit.message_id) or any(a.id == hit.message_id for a in ais):
                        pane.selected_turn_index = idx
                        break
            self.sync_ui()

    async def on_unmount(self) -> None:
        self._cancel_picker_task()
        if self._event_sub is not None:
            with contextlib.suppress(Exception):
                await self._event_sub.close()
            self._event_sub = None
        if self._tick_timer is not None:
            self._tick_timer.stop()
            self._tick_timer = None
        for task in list(self._bg_tasks):
            task.cancel()
        with contextlib.suppress(Exception):
            await self.streams.cancel_all()

    async def action_quit(self) -> None:
        self._cancel_picker_task()
        if self._event_sub is not None:
            with contextlib.suppress(Exception):
                await self._event_sub.close()
            self._event_sub = None
        if self._tick_timer is not None:
            self._tick_timer.stop()
            self._tick_timer = None
        self.layout_store.save(self.workspace, sidebar_open=self.sidebar.is_open)
        await self.streams.cancel_all()
        self.exit()
