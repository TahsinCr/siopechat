"""Keyboard routing, shortcuts, turn selection, clipboard copy, and Esc stack controller."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from textual import events

from ..commands.completer import (
    active_effort_id,
    find_model_entry,
    resolve_model_effort,
    sort_models_latest_first,
)
from ..commands.handlers import apply_turn_action, execute_command
from ..commands.registry import COMMAND_BY_NAME
from ..shortcuts import CHORD_KEYS, CHORD_PREFIX, locked_action_for_key, normalize_key, terminal_key

if TYPE_CHECKING:
    from ..app import SiopeApp

_SYSTEM_LOCKED_ACTIONS = frozenset(
    {"system_copy", "system_paste", "system_select_all", "quit", "system_escape"}
)


class ActionsController:
    """Dispatches keyboard shortcuts, turn selection, Esc stack, and system clipboard."""

    def __init__(self, app: SiopeApp) -> None:
        self.app = app

    def dispatch_bound_action(self, bound: str) -> None:
        app = self.app
        if bound == "effort_cycle_prev":
            app._spawn_bg(self.step_effort(cycle=True, delta=-1))
            return
        if bound == "effort_cycle":
            app._spawn_bg(self.step_effort(cycle=True, delta=1))
            return
        if bound == "pane_swap":
            ids = app.workspace.pane_ids()
            if len(ids) < 2:
                app.notify_toast(app.lang.t("toast_panel_swap_need_two"))
                return
            if app._swap_source_pane_id is not None:
                app._swap_source_pane_id = None
                app._swap_target_pane_id = None
                app.sync_ui()
                app.notify_toast(app.lang.t("toast_panel_swap_cancelled"))
                return
            src_id = app.workspace.focused_id
            src_idx = ids.index(src_id) if src_id in ids else 0
            app._swap_source_pane_id = src_id
            app._swap_target_pane_id = ids[(src_idx + 1) % len(ids)]
            app.sync_ui()
            app.notify_toast(app.lang.t("toast_panel_swap_select", index=src_idx))
            return
        if bound.startswith("pane_index:"):
            idx = int(bound.split(":", 1)[1])
            if app._swap_source_pane_id is not None:
                ids = app.workspace.pane_ids()
                if 0 <= idx < len(ids):
                    target_pid = ids[idx]
                    if target_pid == app._swap_source_pane_id:
                        app._swap_source_pane_id = None
                        app._swap_target_pane_id = None
                        app.sync_ui()
                        app.notify_toast(app.lang.t("toast_panel_swap_cancelled"))
                    else:
                        app._spawn_bg(app.complete_pane_swap(target_pid))
                return
            if app.workspace.focus_index(idx):
                app.sync_ui()
            return
        if bound.startswith("pane_dir:"):
            d = bound.split(":", 1)[1]
            w, h = app._workspace_dimensions()
            if app._swap_source_pane_id is not None:
                target_pid = app.workspace.pane_id_in_direction(
                    app._swap_source_pane_id,
                    d,
                    w,
                    h,  # type: ignore[arg-type]
                )
                if target_pid is not None:
                    app._spawn_bg(app.complete_pane_swap(target_pid))
                return
            if app.workspace.focus_direction(d, w, h):  # type: ignore[arg-type]
                app.sync_ui()
            return
        if bound in {"pane_next", "pane_prev"}:
            if app.workspace.focus_cycle(1 if bound == "pane_next" else -1):
                app.sync_ui()
            return
        if bound in {"scroll_page_up", "scroll_page_down"}:
            view = app.grid.pane_views.get(app.workspace.focused_id)
            if view is not None:
                if bound == "scroll_page_up":
                    view.scroll_page_up(animate=False)
                else:
                    view.scroll_page_down(animate=False)
            return
        cmd_def = COMMAND_BY_NAME.get(bound)
        if cmd_def is not None and cmd_def.requires_args:
            prefill = f"/{cmd_def.name} "
            app.composer.load_text(prefill)
            app.composer.set_cursor_from_offset(len(prefill))
            app.composer.focus()
            return
        app._spawn_bg(execute_command(app, f"/{bound}"))

    def dispatch_shortcut(self, key: str) -> bool:
        app = self.app
        nk = normalize_key(key)
        if app._chord_prefix is not None:
            prefix = app._chord_prefix
            app._chord_prefix = None
            if nk == "escape":
                app._sync_chrome_only()
                return True
            combo = normalize_key(f"{prefix} {nk}")
            if combo:
                locked = locked_action_for_key(combo)
                if locked is not None:
                    app._sync_chrome_only()
                    self.dispatch_bound_action(locked)
                    return True
                bound = app.shortcuts.action_for_key(combo)
                if bound is not None:
                    app._sync_chrome_only()
                    self.dispatch_bound_action(bound)
                    return True
            app.notify_toast(f"Unbound: {prefix} {nk}")
            return True

        if nk in CHORD_KEYS:
            app._chord_prefix = CHORD_PREFIX
            app._sync_chrome_only()
            return True

        candidates = (nk, f"ctrl+{nk[6:]}") if nk.startswith("super+") else (nk,)
        for cand in candidates:
            bound = locked_action_for_key(cand)
            if bound is not None and bound not in _SYSTEM_LOCKED_ACTIONS:
                self.dispatch_bound_action(bound)
                return True
        for cand in candidates:
            bound = app.shortcuts.action_for_key(cand)
            if bound is not None:
                self.dispatch_bound_action(bound)
                return True
        return False

    async def step_effort(
        self, *, index: int | None = None, delta: int = 0, cycle: bool = False
    ) -> None:
        app = self.app
        pane = app.workspace.focused
        acc_key = pane.account_key
        if not acc_key:
            return
        models = sort_models_latest_first(
            await app.completion_cache.get_models(app.backend, acc_key, prefer_cache=True)
        )
        if pane.account_key != acc_key or app.workspace.panes.get(pane.pane_id) is not pane:
            return
        current = find_model_entry(models, pane.model) or (models[0] if models else None)
        if current is None or not current.efforts:
            app.notify_toast("Active model has no effort levels.")
            return
        ordered = sorted(current.efforts, key=lambda e: (e.rank, e.id))
        cur_eff = active_effort_id(current, pane.model, pane.effort)
        cur_idx = next((i for i, e in enumerate(ordered) if e.id == cur_eff), 0)
        if index is not None:
            target_idx = index - 1
            if not (0 <= target_idx < len(ordered)):
                app.notify_toast(
                    f"Effort #{index} unavailable ({current.id} has {len(ordered)} level(s))."
                )
                return
        elif cycle:
            target_idx = (cur_idx + (delta or 1)) % len(ordered)
        else:
            target_idx = max(0, min(len(ordered) - 1, cur_idx + delta))
        chosen = ordered[target_idx]
        real_model, real_effort = resolve_model_effort(current, chosen.id)
        if real_model == pane.model and real_effort == pane.effort:
            return
        pane.model = real_model
        pane.effort = real_effort
        await app.backend.accounts.set_preferences(
            acc_key, default_model=real_model, default_effort=real_effort
        )
        app.sync_ui()

    def move_turn_selection_via_arrows(self, delta: int) -> bool:
        app = self.app
        pane = app.workspace.focused
        if pane.selected_turn_index is None:
            return False
        turns = pane.turns()
        if not turns:
            return False
        pane.selected_turn_index = (pane.selected_turn_index + delta) % len(turns)
        app.sync_ui()
        return True

    def cycle_turn_selection_via_tab(self, forward: bool) -> bool:
        app = self.app
        pane = app.workspace.focused
        if app.composer.text and pane.selected_turn_index is None:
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
        app.sync_ui()
        return True

    @staticmethod
    def clipboard_command(
        *,
        platform: str | None = None,
        which_fn: Callable[[str], str | None] | None = None,
    ) -> tuple[list[str], str] | None:
        plat = platform if platform is not None else sys.platform
        which = which_fn or shutil.which
        if plat == "darwin":
            if which("pbcopy"):
                return (["pbcopy"], "utf-8")
            return None
        if plat == "win32":
            ps = which("pwsh") or which("powershell")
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
            if which("clip"):
                return (["clip"], "utf-16")
            return None
        if os.environ.get("WAYLAND_DISPLAY") and which("wl-copy"):
            return (["wl-copy"], "utf-8")
        if os.environ.get("DISPLAY"):
            if which("xclip"):
                return (["xclip", "-selection", "clipboard"], "utf-8")
            if which("xsel"):
                return (["xsel", "--clipboard", "--input"], "utf-8")
        return None

    def copy_to_clipboard(
        self,
        text: str,
        *,
        cmd_resolver: Callable[[], tuple[list[str], str] | None] | None = None,
    ) -> None:
        app = self.app
        if app.is_headless or not text:
            return
        resolved = cmd_resolver() if cmd_resolver is not None else self.clipboard_command()
        if resolved is None:
            return
        cmd, encoding = resolved

        async def copy() -> None:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                await asyncio.to_thread(
                    subprocess.run,
                    cmd,
                    input=text.encode(encoding),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    timeout=2.0,
                    check=False,
                )

        app._spawn_bg(copy())

    @staticmethod
    def clipboard_read_command(
        *,
        platform: str | None = None,
        which_fn: Callable[[str], str | None] | None = None,
    ) -> tuple[list[str], str] | None:
        plat = platform if platform is not None else sys.platform
        which = which_fn or shutil.which
        if plat == "darwin":
            if which("pbpaste"):
                return (["pbpaste"], "utf-8")
            return None
        if plat == "win32":
            ps = which("pwsh") or which("powershell")
            if ps:
                return (
                    [
                        ps,
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                        "$c = Get-Clipboard -Raw; if ($null -ne $c) { [Console]::Write($c) }",
                    ],
                    "utf-8",
                )
            return None
        if os.environ.get("WAYLAND_DISPLAY") and which("wl-paste"):
            return (["wl-paste", "--no-newline"], "utf-8")
        if os.environ.get("DISPLAY"):
            if which("xclip"):
                return (["xclip", "-o", "-selection", "clipboard"], "utf-8")
            if which("xsel"):
                return (["xsel", "--clipboard", "--output"], "utf-8")
        return None

    async def read_from_clipboard(
        self,
        *,
        cmd_resolver: Callable[[], tuple[list[str], str] | None] | None = None,
    ) -> str:
        app = self.app
        if app.is_headless and cmd_resolver is None:
            return app.clipboard or ""
        resolved = cmd_resolver() if cmd_resolver is not None else self.clipboard_read_command()
        if resolved is None:
            return app.clipboard or ""
        cmd, encoding = resolved
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return app.clipboard or ""
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.decode(encoding, errors="replace")
        return app.clipboard or ""

    def handle_paste_key(self) -> None:
        app = self.app
        if app.is_headless:
            text = app.clipboard or ""
            if text:
                app.composer.focus()
                app.composer.paste_text(text)
            return

        async def _paste() -> None:
            text = await self.read_from_clipboard()
            if not text:
                return
            app.composer.focus()
            app.composer.paste_text(text)

        app._spawn_bg(_paste())

    def handle_copy_key(self) -> None:
        app = self.app
        screen_sel = app.screen.get_selected_text()
        if screen_sel:
            cleaned = "\n".join(ln.rstrip() for ln in screen_sel.splitlines())
            app.copy_to_clipboard(cleaned)
            app.screen.clear_selection()
            app.notify_toast(app.lang.t("toast_copied", what="selection"))
            return
        if app.composer.selected_text:
            app.copy_to_clipboard(app.composer.selected_text)
            app.notify_toast(app.lang.t("toast_copied", what="selection"))
            return
        pane = app.workspace.focused
        if pane.selected_turn_index is not None:
            turns = pane.turns()
            if 0 <= pane.selected_turn_index < len(turns):
                _, ai_msgs = turns[pane.selected_turn_index]
                if ai_msgs and ai_msgs[-1].text:
                    app.copy_to_clipboard(ai_msgs[-1].text)
                    app.notify_toast(app.lang.t("toast_copied", what="response"))

    def handle_voice_enter(self) -> bool:
        app = self.app
        if app.voice.is_recording:
            app._spawn_bg(app.voice.finish())
            return True
        if app.voice.is_transcribing:
            return True
        return False

    def handle_escape_stack(self) -> bool:
        app = self.app
        pane = app.workspace.focused
        now = time.monotonic()
        if app.voice.is_active:
            app._spawn_bg(app.voice.cancel())
            return True
        if app._swap_source_pane_id is not None:
            app._swap_source_pane_id = None
            app._swap_target_pane_id = None
            app.sync_ui()
            app.notify_toast(app.lang.t("toast_panel_swap_cancelled"))
            return True
        if app.picker.model is not None:
            app.pickers.handle_picker_key("escape")
            return True
        if pane.ephemeral_card is not None:
            pane.ephemeral_card = None
            app.sync_ui()
            return True
        if pane.cancel_edit():
            app.composer.reset_input(clear_tags=False)
            app.composer_sigil.refresh()
            app.sync_ui()
            app.notify_toast(app.lang.t("toast_edit_cancelled"))
            return True
        if pane.pending_action is not None:
            pane.pending_action = None
            pane.pending_action_arg = ""
            app.sync_ui()
            return True
        if pane.selected_turn_index is not None:
            pane.selected_turn_index = None
            app.sync_ui()
            return True
        if pane.streaming:
            if now - app._last_esc_t <= 1.2:
                app._last_esc_t = 0.0
                app._spawn_bg(app.stream.cancel_active_stream(pane))
                app.notify_toast("Cancelled active stream.")
            else:
                app._last_esc_t = now
                app.notify_toast("Press Esc again to stop stream.")
            return True
        return False

    async def handle_key(self, event: events.Key) -> None:
        app = self.app
        key = normalize_key(terminal_key(event.key))
        pane = app.workspace.focused

        if app.pickers.handle_shortcut_capture_key(key):
            event.prevent_default()
            event.stop()
            return

        if app._chord_prefix is not None:
            self.dispatch_shortcut(key)
            event.prevent_default()
            event.stop()
            return

        if key in {"ctrl+q", "super+q"}:
            event.prevent_default()
            event.stop()
            await app.action_quit()
            return

        if key in {"ctrl+c", "super+c"}:
            self.handle_copy_key()
            event.prevent_default()
            event.stop()
            return

        if key in {"ctrl+v", "super+v"}:
            self.handle_paste_key()
            event.prevent_default()
            event.stop()
            return

        if (
            app.picker.model is not None
            and key in {"up", "down", "tab", "enter"}
            and app.pickers.handle_picker_key(key)
        ):
            event.prevent_default()
            event.stop()
            return

        if key == "escape":
            event.prevent_default()
            event.stop()
            self.handle_escape_stack()
            return

        if app._swap_source_pane_id is not None and app.picker.model is None:
            ids = app.workspace.pane_ids()
            src_id = app._swap_source_pane_id
            if src_id not in ids or len(ids) < 2:
                app._swap_source_pane_id = None
                app._swap_target_pane_id = None
                app.sync_ui()
            elif key in {"left", "right", "up", "down", "tab", "shift+tab"}:
                cur_target = app._swap_target_pane_id
                if cur_target not in ids or cur_target == src_id:
                    others = [pid for pid in ids if pid != src_id]
                    cur_target = others[0]
                if key in {"tab", "shift+tab"}:
                    others = [pid for pid in ids if pid != src_id]
                    step = 1 if key == "tab" else -1
                    idx = others.index(cur_target) if cur_target in others else 0
                    app._swap_target_pane_id = others[(idx + step) % len(others)]
                else:
                    w, h = app._workspace_dimensions()
                    nxt = app.workspace.pane_id_in_direction(cur_target, key, w, h)  # type: ignore[arg-type]
                    if nxt == src_id:
                        nxt = app.workspace.pane_id_in_direction(src_id, key, w, h)  # type: ignore[arg-type]
                    if nxt is not None and nxt != src_id:
                        app._swap_target_pane_id = nxt
                    else:
                        others = [pid for pid in ids if pid != src_id]
                        step = 1 if key in {"right", "down"} else -1
                        idx = others.index(cur_target) if cur_target in others else 0
                        app._swap_target_pane_id = others[(idx + step) % len(others)]
                app.sync_ui()
                event.prevent_default()
                event.stop()
                return
            elif key == "enter":
                target_pid = app._swap_target_pane_id
                if target_pid and target_pid in ids and target_pid != src_id:
                    await app.complete_pane_swap(target_pid)
                event.prevent_default()
                event.stop()
                return

        if key == "enter" and self.handle_voice_enter():
            event.prevent_default()
            event.stop()
            return

        if pane.selected_turn_index is not None and app.picker.model is None:
            if key in {"up", "down"} and self.move_turn_selection_via_arrows(
                -1 if key == "up" else 1
            ):
                event.prevent_default()
                event.stop()
                return
            if key == "enter" and pane.pending_action is not None:
                act = pane.pending_action
                arg = pane.pending_action_arg
                pane.pending_action = None
                pane.pending_action_arg = ""
                await apply_turn_action(app, act, arg)
                event.prevent_default()
                event.stop()
                return

        if self.dispatch_shortcut(key):
            event.prevent_default()
            event.stop()
