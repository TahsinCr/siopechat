"""SiopeApp: Textual v2 orchestrator for split panes, sidebar, composer, Esc stack, and streams."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
from bisect import bisect_right
from typing import Any, Literal

from siopechat_backend import MessageRecord, SiopeBackend
from textual import constants, events
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.driver import Driver
from textual.widgets import Static

from . import __version__
from .audio import VoiceController, is_sounddevice_warm, warmup_sounddevice
from .commands.completer import CompletionCache
from .commands.handlers.system import open_news_card
from .controllers import (
    ActionsController,
    PickerController,
    SessionController,
    StreamController,
)
from .lang import LanguageBundle, available_locales, detect_system_locale, load_language_checked
from .mascot import MascotRenderer
from .shortcuts import ShortcutManager
from .state import (
    SIDEBAR_TARGET_WIDTH,
    PaneState,
    SessionLayoutStore,
    StreamManager,
    WorkspaceManager,
)
from .theme import DEFAULT_THEME, Theme, build_tcss, load_theme
from .widgets.chat_pane import ChatPaneView, build_turn_cache_key, precompute_turns_for_pane
from .widgets.composer import ComposerWidget
from .widgets.picker import InlinePicker
from .widgets.sidebar import RightSidebar
from .widgets.status_bar import StatusBarWidget, StreamingBarWidget
from .widgets.workspace import WorkspaceGrid

_SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


def _make_isolated_linux_driver_class() -> type[Driver]:
    """LinuxDriver subclass using a private dup of stderr so fd 2 redirects cannot mute TUI output."""
    from textual.drivers.linux_driver import LinuxDriver

    class _IsolatedStderrLinuxDriver(LinuxDriver):
        def __init__(
            self,
            app: App[Any],
            *,
            debug: bool = False,
            mouse: bool = True,
            size: tuple[int, int] | None = None,
        ) -> None:
            super().__init__(app, debug=debug, mouse=mouse, size=size)
            self._dup_file: Any = None
            orig = self._file
            try:
                fd = orig.fileno() if orig is not None else -1
            except Exception:
                fd = -1
            if fd >= 0:
                try:
                    dup_fd = os.dup(fd)
                    enc = getattr(orig, "encoding", None) or "utf-8"
                    errs = getattr(orig, "errors", None) or "replace"
                    self._dup_file = os.fdopen(dup_fd, "w", encoding=enc, errors=errs, closefd=True)
                    self._file = self._dup_file
                except OSError:
                    self._dup_file = None

        def close(self) -> None:
            try:
                super().close()
            finally:
                dup_file, self._dup_file = self._dup_file, None
                if dup_file is not None:
                    with contextlib.suppress(Exception):
                        dup_file.close()

    return _IsolatedStderrLinuxDriver


class SiopeApp(App[None]):
    """Zero-popup, Textual split-pane workspace powered cleanly by SiopeBackend."""

    ENABLE_COMMAND_PALETTE = False

    def get_driver_class(self) -> type[Driver]:
        if constants.DRIVER is None and sys.platform != "win32":
            return _make_isolated_linux_driver_class()
        return super().get_driver_class()

    def __init__(self, backend: SiopeBackend, *, initial_settings: Any = None) -> None:
        from .tui_config import TuiConfigStore

        App.__init__(self, ansi_color=True)
        self.backend = backend
        self._theme_dirs = (backend.paths.config_dir / "themes",)
        self._lang_dirs = (backend.paths.config_dir / "lang",)
        self.tui_config_store = TuiConfigStore(backend.paths.config_dir)
        has_tui_config = self.tui_config_store.path.is_file()
        self.tui_config = self.tui_config_store.load()
        self._initial_settings: Any = initial_settings
        cfg = initial_settings
        cfg_extra = dict(getattr(cfg, "extra", None) or {})
        theme_name = str(
            (self.tui_config.theme if has_tui_config else cfg_extra.get("theme"))
            or self.tui_config.theme
            or DEFAULT_THEME
        )
        if not has_tui_config and theme_name != self.tui_config.theme:
            self.tui_config.theme = theme_name
        loaded_theme, theme_err = load_theme(theme_name, extra_dirs=self._theme_dirs)
        lang_pref = self.tui_config.language or "auto"
        initial_lang = (
            detect_system_locale(available=available_locales(extra_dirs=self._lang_dirs))
            if lang_pref == "auto"
            else lang_pref
        )
        was_existing_install = bool(
            self.tui_config.language_initialized or cfg_extra.get("language_initialized")
        )
        last_seen_version = self.tui_config.last_seen_version or cfg_extra.get("last_seen_version")
        self._show_news_on_startup: bool = (
            isinstance(last_seen_version, str)
            and bool(last_seen_version)
            and last_seen_version != __version__
        ) or (last_seen_version is None and was_existing_install)
        extra_dirty = False
        pending_lang: str | None = None
        if not was_existing_install:
            self.tui_config.language_initialized = True
            pending_lang = initial_lang
            extra_dirty = True
        if last_seen_version != __version__:
            self.tui_config.last_seen_version = __version__
            extra_dirty = True
        if extra_dirty:
            self.tui_config_store.save(self.tui_config)
        self._pending_startup_settings: tuple[str | None, dict[str, Any]] | None = (
            (pending_lang, cfg_extra) if pending_lang is not None else None
        )
        loaded_lang, lang_err = load_language_checked(initial_lang, extra_dirs=self._lang_dirs)
        self.app_theme: Theme = loaded_theme
        self.lang: LanguageBundle = loaded_lang
        self.date_time_format: str = self.tui_config.date_time_format or "auto"
        self.daemon_state: str = str(
            (getattr(backend, "server_hello", None) or {}).get("state") or "active"
        )
        self.backend_version: str = str(
            (getattr(backend, "server_hello", None) or {}).get("daemon_version") or ""
        )
        hello_notice = (getattr(backend, "server_hello", None) or {}).get("update_notice")
        self.backend_update_version: str | None = (
            str(hello_notice.get("latest_version"))
            if isinstance(hello_notice, dict)
            and hello_notice.get("update_available")
            and hello_notice.get("latest_version")
            else None
        )
        self._startup_toasts: list[str] = []
        if theme_err:
            self._startup_toasts.append(
                self.lang.t("theme_format_error", theme=theme_name, error=theme_err)
            )
        if lang_err:
            self._startup_toasts.append(
                self.lang.t("lang_format_error", locale=initial_lang, error=lang_err)
            )
        self.show_thinking: bool = bool(
            self.tui_config.show_thinking
            if has_tui_config
            else cfg_extra.get("show_thinking", self.tui_config.show_thinking)
        )
        self.tui_config.show_thinking = self.show_thinking
        shortcut_source = (
            {"shortcuts": self.tui_config.shortcuts} if self.tui_config.shortcuts else cfg_extra
        )
        raw_shortcuts = shortcut_source.get("shortcuts")
        self.shortcuts = ShortcutManager.from_settings_extra(shortcut_source)
        self._pending_shortcuts_cleanup: bool = (
            isinstance(raw_shortcuts, dict) and self.shortcuts.to_settings_dict() != raw_shortcuts
        )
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
        self._swap_source_pane_id: str | None = None
        self._swap_target_pane_id: str | None = None
        self.available_update_version: str | None = None
        self._capture_chord_pending: bool = False
        self._picker_task: asyncio.Task[None] | None = None
        self._event_sub: Any = None
        self._sync_bg_task: asyncio.Task[None] | None = None
        self._update_task: asyncio.Task[None] | None = None
        self._deferred_precompute_tasks: dict[str, asyncio.Task[None]] = {}
        self._layout_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task[None]] = set()

        self.stream = StreamController(self)
        self.session = SessionController(self)
        self.pickers = PickerController(self)
        self.actions = ActionsController(self)
        self.voice = VoiceController(self)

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
            on_picker_key=self.pickers.handle_picker_key,
            on_copy_key=self.actions.handle_copy_key,
            on_paste_key=self.actions.handle_paste_key,
            on_tab_fallback=self.actions.cycle_turn_selection_via_tab,
            on_up_down_fallback=self.actions.move_turn_selection_via_arrows,
            on_shortcut_key=self.actions.dispatch_shortcut,
            on_capture_key=self.pickers.handle_shortcut_capture_key,
            on_escape_key=self.actions.handle_escape_stack,
            on_voice_enter=self.actions.handle_voice_enter,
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
        startup_settings = self._initial_settings
        self._initial_settings = None
        if self._pending_startup_settings is not None:
            init_lang, init_extra = self._pending_startup_settings
            self._pending_startup_settings = None
            if init_lang is not None:
                if init_extra:
                    startup_settings = await self.backend.settings.update(
                        language=init_lang, extra=init_extra
                    )
                else:
                    startup_settings = await self.backend.settings.update(language=init_lang)
            elif init_extra:
                startup_settings = await self.backend.settings.update(extra=init_extra)
        if self._pending_shortcuts_cleanup:
            self._pending_shortcuts_cleanup = False
            await self.persist_shortcuts()
        if startup_settings is None:
            with contextlib.suppress(Exception):
                startup_settings = await self.backend.settings.get()
        await self.session.refresh_accounts_cache()
        restored = await self.session.restore_session_layout()
        if restored:
            await self.session.sanitize_restored_panes(settings=startup_settings)
            await self._enforce_workspace_bounds()
        else:
            await self.session.init_default_pane(settings=startup_settings)
        await self._rebuild_workspace_grid()
        if self._show_news_on_startup:
            self._show_news_on_startup = False
            open_news_card(self, self.workspace.focused)
        self.sync_ui()
        for toast in self._startup_toasts:
            self.notify_toast(toast)
        self._startup_toasts.clear()
        self.composer.focus()
        self._tick_timer = self.set_interval(0.06, self._on_animation_tick)
        self._event_sub = await self.backend.events.subscribe(self.session.handle_backend_event)
        self._spawn_bg(self._startup_catalogs_and_sync(settings=startup_settings))
        if not is_sounddevice_warm():
            self._spawn_bg(asyncio.to_thread(warmup_sounddevice))

    # ------------------------------------------------------------------
    # Thin delegation helpers preserving public/test method signatures
    # ------------------------------------------------------------------

    async def _startup_catalogs_and_sync(self, *, settings: Any = None) -> None:
        await self.session.startup_catalogs_and_sync(settings=settings)

    async def safe_evict_chat(self, chat_id: str) -> None:
        with contextlib.suppress(Exception):
            await self.backend.chats.evict(chat_id)

    def cancel_deferred_precompute(self, pane_id: str) -> None:
        task = self._deferred_precompute_tasks.pop(pane_id, None)
        if task is not None and not task.done():
            task.cancel()

    def run_background_sync_now(
        self,
        *,
        account_key: str | None = None,
        chat_id: str | None = None,
        notify: bool = False,
    ) -> asyncio.Task[None]:
        return self.session.run_background_sync_now(
            account_key=account_key, chat_id=chat_id, notify=notify
        )

    async def run_background_sync(
        self,
        *,
        account_key: str | None = None,
        chat_id: str | None = None,
        notify: bool = False,
    ) -> None:
        await self.session.run_background_sync(
            account_key=account_key, chat_id=chat_id, notify=notify
        )

    def run_chat_sync_now(self, chat_id: str, *, notify: bool = True) -> asyncio.Task[None]:
        return self.session.run_chat_sync_now(chat_id, notify=notify)

    async def _refresh_accounts_cache(self) -> None:
        await self.session.refresh_accounts_cache()

    async def load_chat_into_pane(
        self, pane_id: str, chat_id: str, *, rebuild_sync: bool = True
    ) -> None:
        await self.session.load_chat_into_pane(pane_id, chat_id, rebuild_sync=rebuild_sync)

    async def _apply_loaded_window(self, pane: PaneState, chat_id: str, window: Any) -> None:
        await self.session.apply_loaded_window(pane, chat_id, window)

    def schedule_precreate_chat(self, pane: PaneState) -> None:
        self.stream.schedule_precreate_chat(pane)

    async def _send_prompt(self, pane: PaneState, prompt: str) -> None:
        await self.stream.send_prompt(pane, prompt)

    def start_turn_stream(self, pane: PaneState, coro_factory: Any) -> None:
        self.stream.start_turn_stream(pane, coro_factory)

    async def cancel_active_stream(self, pane: PaneState) -> None:
        await self.stream.cancel_active_stream(pane)

    async def on_composer_widget_submitted(self, event: ComposerWidget.Submitted) -> None:
        await self.stream.submit_composer(event.text)

    async def on_composer_widget_input_changed(self, event: ComposerWidget.InputChanged) -> None:
        await self.pickers.on_composer_input_changed(event)

    async def open_account_picker(self) -> None:
        await self.pickers.open_account_picker()

    def open_theme_picker(self) -> None:
        self.pickers.open_theme_picker()

    def open_language_picker(self) -> None:
        self.pickers.open_language_picker()

    def open_shortcuts_picker(self) -> None:
        self.pickers.open_shortcuts_picker()

    def open_shortcut_capture(self, action: str) -> None:
        self.pickers.open_shortcut_capture(action)

    async def open_model_picker(self) -> None:
        await self.pickers.open_model_picker()

    async def open_effort_picker(self) -> None:
        await self.pickers.open_effort_picker()

    def open_search_results_picker(self, query: str, hits: tuple[Any, ...]) -> None:
        self.pickers.open_search_results_picker(query, hits)

    @staticmethod
    def _clipboard_command() -> tuple[list[str], str] | None:
        return ActionsController.clipboard_command(platform=sys.platform, which_fn=shutil.which)

    def copy_to_clipboard(self, text: str) -> None:
        super().copy_to_clipboard(text)
        self.actions.copy_to_clipboard(text, cmd_resolver=self._clipboard_command)

    def on_paste(self, event: events.Paste) -> None:
        if not self.composer.has_focus:
            self.composer.focus()
            self.composer.paste_text(event.text)
            event.prevent_default()
            event.stop()

    async def on_key(self, event: events.Key) -> None:
        await self.actions.handle_key(event)

    # ------------------------------------------------------------------
    # Theme, chrome, workspace layout, and viewport turn precomputation
    # ------------------------------------------------------------------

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
        voice_active = self.voice.is_active
        any_streaming = False
        any_welcome = False
        drained = False
        for p in self.workspace.panes.values():
            if p.streaming:
                any_streaming = True
                if p.drain_pending_stream():
                    drained = True
            elif not p.messages and p.ephemeral_card is None:
                any_welcome = True
        if not any_streaming and not any_welcome and not voice_active:
            return
        pane = self.workspace.focused
        if voice_active:
            self.voice.tick_meter()
        self._anim_half_tick = not self._anim_half_tick
        if self._anim_half_tick:
            self._frame_idx = (self._frame_idx + 1) % self.mascot.frame_count
        elif not drained and not voice_active:
            return
        spinner = _SPINNER[self._frame_idx % len(_SPINNER)]
        cols = max(20, self.size.width or 80)
        if voice_active or (pane.streaming and self._anim_half_tick):
            self.streaming_bar.sync_stream(
                pane,
                frame_idx=self._frame_idx,
                spinner=spinner,
                width=cols,
                voice=self.voice.snapshot() if voice_active else None,
            )
        if not any_streaming and not any_welcome:
            return
        selections = self.screen.selections
        self.grid.sync_all(
            self.workspace,
            has_accounts=bool(self._accounts_cache),
            frame_idx=self._frame_idx,
            spinner=spinner,
            thinking_key=self._thinking_shortcut(),
            prompt_collapse_key=self._prompt_collapse_shortcut(),
            available_update_version=self.available_update_version,
            backend_version=self.backend_version,
            backend_update_version=self.backend_update_version,
            animated_only=True,
            skip_widgets=set(selections) if selections else None,
        )

    def _thinking_shortcut(self) -> str:
        return self.shortcuts.key_for("thinking") or "ctrl+x r"

    def _prompt_collapse_shortcut(self) -> str:
        return self.shortcuts.key_for("collapse-prompts") or "ctrl+r"

    def sync_ui(self, *, pane_id: str | None = None) -> None:
        """Update affected chat panes and the focused pane's controls."""
        self.grid.sync_all(
            self.workspace,
            has_accounts=bool(self._accounts_cache),
            frame_idx=self._frame_idx,
            spinner=_SPINNER[self._frame_idx % len(_SPINNER)],
            thinking_key=self._thinking_shortcut(),
            prompt_collapse_key=self._prompt_collapse_shortcut(),
            available_update_version=self.available_update_version,
            backend_version=self.backend_version,
            backend_update_version=self.backend_update_version,
            swap_source_pane_id=self._swap_source_pane_id,
            swap_target_pane_id=self._swap_target_pane_id,
            pane_id=pane_id,
        )
        if pane_id is None or pane_id == self.workspace.focused_id:
            if self.sidebar.is_open:
                self.sidebar.sync_state(self.workspace.focused)
            self._sync_chrome_only()

    def notify_toast(self, message: str, *, ttl: float = 4.5) -> None:
        self.status_bar.set_toast(message, ttl=ttl)
        self._sync_chrome_only()

    def _pane_for_chat(self, chat_id: str) -> PaneState | None:
        pid = self.workspace.find_pane_for_chat(chat_id)
        if pid:
            return self.workspace.panes.get(pid)
        pane = self.workspace.panes.get(chat_id)
        if pane is not None and pane.chat_id is None:
            return pane
        return None

    async def _precompute_pane_turns_offthread(
        self,
        pane: PaneState,
        messages: list[MessageRecord],
        *,
        override_size: tuple[int, int] | None = None,
        max_turns: int | None = None,
    ) -> bool | None:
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
        turns = pane.turns(messages)
        if not turns:
            return False
        t_key = self._thinking_shortcut()
        p_key = self._prompt_collapse_shortcut()
        theme, lang = self.app_theme, self.lang

        ordered_indices = list(range(len(turns) - 1, -1, -1))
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
                theme_name=theme.name,
                provider=pane.provider,
                selected=pane.selected_turn_index == idx,
                collapse_prompts=pane.collapse_prompts,
                show_thinking=self.show_thinking,
                thinking_key=t_key,
                prompt_collapse_key=p_key,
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
        cached = await asyncio.to_thread(
            precompute_turns_for_pane,
            turns,
            col_width=col_width,
            left_pad=left_pad,
            theme=theme,
            provider=pane.provider,
            collapse_prompts=pane.collapse_prompts,
            show_thinking=self.show_thinking,
            thinking_label=lang.t("thinking"),
            expand_hint=lang.t("thinking_expand", shortcut=t_key),
            collapse_hint=lang.t("thinking_collapse", shortcut=t_key),
            prompt_expand_hint=lang.t("prompt_expand", shortcut=p_key),
            prompt_collapse_hint=lang.t("prompt_collapse", shortcut=p_key),
            thinking_key=t_key,
            prompt_collapse_key=p_key,
            indices=uncached_indices,
            selected_turn_index=pane.selected_turn_index,
        )
        if (
            pane.chat_id != chat_id
            or self.grid.pane_views.get(pane.pane_id) is not view
            or self.app_theme is not theme
            or self.lang is not lang
        ):
            return None
        view._turn_cache.update(cached)
        view.invalidate_body()
        return has_more

    async def _finish_deferred_precompute(self, pane: PaneState, *, max_turns: int = 8) -> None:
        pane_id, chat_id = pane.pane_id, pane.chat_id
        view = self.grid.pane_views.get(pane_id)
        while view is not None and pane.messages:
            has_more = await self._precompute_pane_turns_offthread(
                pane, pane.messages, max_turns=max_turns
            )
            if (
                self.workspace.panes.get(pane_id) is not pane
                or pane.chat_id != chat_id
                or self.grid.pane_views.get(pane_id) is not view
            ):
                return
            if has_more is None:
                await asyncio.sleep(0)
                continue
            view._defer_uncached_turns = has_more
            self.sync_ui(pane_id=pane_id)
            if not has_more:
                return
            await asyncio.sleep(0)

    def schedule_deferred_precompute(self, pane: PaneState) -> None:
        pane_id = pane.pane_id
        previous = self._deferred_precompute_tasks.get(pane_id)
        if previous is not None:
            previous.cancel()
        task = self._spawn_bg(self._finish_deferred_precompute(pane))
        self._deferred_precompute_tasks[pane_id] = task

        def clear(done: asyncio.Task[None]) -> None:
            if self._deferred_precompute_tasks.get(pane_id) is done:
                self._deferred_precompute_tasks.pop(pane_id)

        task.add_done_callback(clear)

    async def _rebuild_panes_with_rects(self, rects: dict[str, tuple[int, int, int, int]]) -> None:
        deferred: list[PaneState] = []
        for p in list(self.workspace.panes.values()):
            if p.messages and p.pane_id in rects:
                _, _, rw, rh = rects[p.pane_id]
                view = self.grid.pane_views.get(p.pane_id)
                if view is not None and view._last_turn_lines:
                    view._defer_uncached_turns = True
                    deferred.append(p)
                else:
                    has_more = await self._precompute_pane_turns_offthread(
                        p, p.messages, override_size=(rw, rh), max_turns=1
                    )
                    if view is not None:
                        view._defer_uncached_turns = has_more is not False
                    if has_more is not False:
                        deferred.append(p)
        with self.batch_update():
            await self._rebuild_workspace_grid(pane_rects=rects)
            self.sync_ui()
        for pane in deferred:
            self.schedule_deferred_precompute(pane)

    async def split_focused(self, direction: Literal["h", "v"]) -> None:
        self._swap_source_pane_id = None
        self._swap_target_pane_id = None
        async with self._layout_lock:
            w, h = self._workspace_dimensions()
            new_pane, err = self.workspace.split(direction, w, h)
            if new_pane is None:
                self.notify_toast(self.lang.t("toast_min_size") if "minimum" in err else err)
                return
            rects = self.workspace.root.compute_rects(0, 0, w, h)
            await self._rebuild_panes_with_rects(rects)

    async def swap_panes_by_index(self, idx_a: int, idx_b: int) -> None:
        self._swap_source_pane_id = None
        self._swap_target_pane_id = None
        async with self._layout_lock:
            ids = self.workspace.pane_ids()
            if not (0 <= idx_a < len(ids) and 0 <= idx_b < len(ids)):
                self.notify_toast(f"Pane index out of range (0..{max(0, len(ids) - 1)}).")
                return
            if idx_a == idx_b:
                self.sync_ui()
                return
            source_pid = ids[idx_a]
            target_pid = ids[idx_b]
            if not self.workspace.swap_pane_ids(source_pid, target_pid):
                return
            self.workspace.focused_id = source_pid
            w, h = self._workspace_dimensions()
            rects = self.workspace.root.compute_rects(0, 0, w, h)
            await self._rebuild_panes_with_rects(rects)
            self.notify_toast(self.lang.t("toast_panel_swapped", a=idx_a, b=idx_b))

    async def complete_pane_swap(self, target_pane_id: str) -> None:
        source_pid = self._swap_source_pane_id
        self._swap_source_pane_id = None
        self._swap_target_pane_id = None
        if (
            not source_pid
            or source_pid == target_pane_id
            or source_pid not in self.workspace.panes
            or target_pane_id not in self.workspace.panes
        ):
            self.sync_ui()
            return
        async with self._layout_lock:
            ids = self.workspace.pane_ids()
            idx_a = ids.index(source_pid) if source_pid in ids else 0
            idx_b = ids.index(target_pane_id) if target_pane_id in ids else 0
            if not self.workspace.swap_pane_ids(source_pid, target_pane_id):
                self.sync_ui()
                return
            self.workspace.focused_id = source_pid
            w, h = self._workspace_dimensions()
            rects = self.workspace.root.compute_rects(0, 0, w, h)
            await self._rebuild_panes_with_rects(rects)
            self.notify_toast(self.lang.t("toast_panel_swapped", a=idx_a, b=idx_b))

    async def close_focused_pane(self) -> None:
        self._swap_source_pane_id = None
        self._swap_target_pane_id = None
        async with self._layout_lock:
            cur_id = self.workspace.focused_id
            removed = self.workspace.close_pane(cur_id)
            if removed is None:
                self.notify_toast("Cannot close the last pane.")
                return
            removed.cancel_background_tasks()
            self.cancel_deferred_precompute(removed.pane_id)
            if removed.chat_id and not self.streams.is_pane_streaming(removed):
                await self.safe_evict_chat(removed.chat_id)
            w, h = self._workspace_dimensions()
            rects = self.workspace.root.compute_rects(0, 0, w, h)
            await self._rebuild_panes_with_rects(rects)

    async def _resync_panes_offthread(self, *, wait_layout: bool = True) -> None:
        if wait_layout:
            await asyncio.sleep(0.01)
        deferred: list[PaneState] = []
        for p in list(self.workspace.panes.values()):
            if not p.messages:
                continue
            has_more = await self._precompute_pane_turns_offthread(p, p.messages, max_turns=2)
            view = self.grid.pane_views.get(p.pane_id)
            if view is not None:
                view._defer_uncached_turns = has_more is not False
            if has_more is not False:
                deferred.append(p)
        self.sync_ui()
        for pane in deferred:
            self.schedule_deferred_precompute(pane)

    def _sync_chrome_only(self) -> None:
        pane = self.workspace.focused
        spinner = _SPINNER[self._frame_idx % len(_SPINNER)]
        cols = max(20, self.size.width or 80)
        if cols != self._last_cols:
            self._last_cols = cols
            self.top_rule.update("─" * cols)
            self.bot_rule.update("─" * cols)
            self.picker.set_width(cols)
        self.top_rule.set_class(
            pane.streaming or self.picker.model is not None or self.voice.is_active, "focused"
        )
        self.streaming_bar.sync_stream(
            pane,
            frame_idx=self._frame_idx,
            spinner=spinner,
            width=cols,
            voice=self.voice.snapshot() if self.voice.is_active else None,
        )
        ids = self.workspace.pane_ids()
        focused_pos = ids.index(pane.pane_id) if pane.pane_id in ids else 0
        swap_idx: int | None = None
        if self._swap_source_pane_id is not None:
            if self._swap_source_pane_id in ids:
                swap_idx = ids.index(self._swap_source_pane_id)
            else:
                self._swap_source_pane_id = None
                self._swap_target_pane_id = None
        self.status_bar.sync_status(
            pane,
            pane_count=len(ids),
            focused_idx=focused_pos,
            width=cols,
            chord_prefix=self._chord_prefix,
            swap_source_idx=swap_idx,
            daemon_state=self.daemon_state,
            backend_version=self.backend_version,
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
        async with self._layout_lock:
            w, h = self._workspace_dimensions()
            closed = self.workspace.enforce_bounds(w, h)
            if closed:
                if self._swap_source_pane_id not in self.workspace.panes:
                    self._swap_source_pane_id = None
                    self._swap_target_pane_id = None
                for removed in closed:
                    removed.cancel_background_tasks()
                    self.cancel_deferred_precompute(removed.pane_id)
                    if removed.chat_id and not self.streams.is_pane_streaming(removed):
                        await self.safe_evict_chat(removed.chat_id)
                await self._rebuild_workspace_grid()
                self.notify_toast(self.lang.t("toast_evicted_hint"))

    async def on_chat_pane_view_pane_clicked(self, event: ChatPaneView.PaneClicked) -> None:
        if self.screen.get_selected_text():
            return
        if self._swap_source_pane_id is not None:
            if event.pane_id in self.workspace.panes and event.pane_id != self._swap_source_pane_id:
                await self.complete_pane_swap(event.pane_id)
            else:
                self._swap_source_pane_id = None
                self._swap_target_pane_id = None
                self.sync_ui()
                self.notify_toast(self.lang.t("toast_panel_swap_cancelled"))
            self.composer.focus()
            return
        if event.pane_id in self.workspace.panes:
            if self.workspace.focused_id != event.pane_id:
                self.workspace.focused_id = event.pane_id
                self.sync_ui()
            self.composer.focus()

    async def action_toggle_sidebar(self) -> None:
        target_open = not self.sidebar.is_open
        if target_open:
            self.sidebar.sync_state(self.workspace.focused)
        self.sidebar.animate_open(target_open)
        if target_open:
            await self._enforce_workspace_bounds()
        self._sync_chrome_only()
        await self._resync_panes_offthread()

    async def _apply_show_thinking(self, show: bool) -> None:
        self.show_thinking = show
        self.tui_config.show_thinking = show
        self.save_tui_config()
        for view in self.grid.pane_views.values():
            view._show_thinking = show
        extra = dict((await self.backend.settings.get()).extra)
        extra["show_thinking"] = show
        await self.backend.settings.update(extra=extra)
        await self._resync_panes_offthread(wait_layout=False)

    async def action_toggle_thinking(self) -> None:
        await self._apply_show_thinking(not self.show_thinking)

    async def set_theme_name(self, name: str) -> None:
        theme, err = load_theme(name, extra_dirs=self._theme_dirs)
        if err:
            self.picker.show_model(None)
            self.notify_toast(self.lang.t("theme_format_error", theme=name, error=err))
            self.sync_ui()
            return
        self.app_theme = theme
        self.tui_config.theme = name
        self.save_tui_config()
        self._apply_stylesheet()
        self.composer.apply_app_theme(self.app_theme)
        self.sidebar.apply_theme_and_lang(self.app_theme, self.lang)
        self.picker.apply_theme(self.app_theme)
        self.streaming_bar.apply_theme_and_lang(self.app_theme, self.lang)
        self.status_bar.apply_theme_and_lang(self.app_theme, self.lang)
        for view in self.grid.pane_views.values():
            view.set_theme_and_lang(self.app_theme, self.lang, show_thinking=self.show_thinking)
        extra = dict((await self.backend.settings.get()).extra)
        extra["theme"] = name
        await self.backend.settings.update(extra=extra)
        self.picker.show_model(None)
        self.sync_ui()

    def save_tui_config(self) -> None:
        self.tui_config_store.save(self.tui_config)

    def set_date_time_format(self, fmt: str) -> None:
        self.date_time_format = fmt
        self.tui_config.date_time_format = fmt
        self.save_tui_config()
        self.picker.show_model(None)
        self.notify_toast(self.lang.t("toast_datetime_set", fmt=fmt))
        self.sync_ui()

    def on_daemon_state_change(self, state: str) -> None:
        prev = self.daemon_state
        self.daemon_state = state
        if not self.screen_stack:
            return
        with contextlib.suppress(Exception):
            if state == "updating" and prev != "updating":
                self.notify_toast(self.lang.t("toast_backend_updating"))
            elif state == "active" and prev == "updating":
                self.notify_toast(self.lang.t("toast_backend_updated"))
            else:
                self._sync_chrome_only()

    async def set_language(self, locale: str) -> None:
        target = (
            detect_system_locale(available=available_locales(extra_dirs=self._lang_dirs))
            if locale == "auto"
            else locale
        )
        bundle, err = load_language_checked(target, extra_dirs=self._lang_dirs)
        if err:
            self.picker.show_model(None)
            self.notify_toast(self.lang.t("lang_format_error", locale=locale, error=err))
            self.sync_ui()
            return
        self.lang = bundle
        self.tui_config.language = locale
        self.tui_config.language_initialized = True
        self.save_tui_config()
        self.composer.placeholder = self.lang.t("composer_placeholder")
        self.sidebar.apply_theme_and_lang(self.app_theme, self.lang)
        self.streaming_bar.apply_theme_and_lang(self.app_theme, self.lang)
        self.status_bar.apply_theme_and_lang(self.app_theme, self.lang)
        for view in self.grid.pane_views.values():
            view.set_theme_and_lang(self.app_theme, self.lang, show_thinking=self.show_thinking)
        self.picker.show_model(None)
        self.sync_ui()

    async def persist_shortcuts(self) -> None:
        sc = self.shortcuts.to_settings_dict()
        self.tui_config.shortcuts = sc
        self.save_tui_config()
        extra = dict((await self.backend.settings.get()).extra)
        extra["shortcuts"] = sc
        await self.backend.settings.update(extra=extra)

    async def _shutdown_runtime(self) -> None:
        current_task = asyncio.current_task()
        self.pickers.cancel_picker_task()
        if self._event_sub is not None:
            with contextlib.suppress(Exception):
                await self._event_sub.close()
            self._event_sub = None
        if self._tick_timer is not None:
            self._tick_timer.stop()
            self._tick_timer = None
        to_cancel: list[asyncio.Task[Any]] = []
        for task in list(self._bg_tasks):
            if task is not current_task and not task.done():
                task.cancel()
                to_cancel.append(task)
        for task in (self._resize_task, self._sync_bg_task, self._update_task):
            if task is not None and task is not current_task and not task.done():
                task.cancel()
                if task not in to_cancel:
                    to_cancel.append(task)
        for task in self._deferred_precompute_tasks.values():
            if task is not current_task and not task.done():
                task.cancel()
                if task not in to_cancel:
                    to_cancel.append(task)
        self._deferred_precompute_tasks.clear()
        for pane in self.workspace.panes.values():
            pane.cancel_background_tasks()
        if to_cancel:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    asyncio.gather(*to_cancel, return_exceptions=True), timeout=1.0
                )
        with contextlib.suppress(Exception):
            await self.voice.shutdown()
        with contextlib.suppress(Exception):
            await self.streams.cancel_all()

    async def on_unmount(self) -> None:
        await self._shutdown_runtime()

    async def action_quit(self) -> None:
        try:
            self.layout_store.save(self.workspace, sidebar_open=self.sidebar.is_open)
        except OSError as exc:
            self.log.warning(f"Could not save workspace layout: {exc}")
        await self._shutdown_runtime()
        self.exit()
