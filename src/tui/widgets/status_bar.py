"""Live streaming strip and single-source-of-truth whisper status/notification bar."""

from __future__ import annotations

import time

from rich.cells import cell_len
from rich.text import Text
from textual.widgets import Static

from ..lang import LanguageBundle
from ..mascot import MascotRenderer
from ..state import PaneState
from ..theme import PROVIDERS, Theme, rich_style, sparkline


def _resolve_provider_key(state: PaneState) -> str:
    if state.provider:
        return state.provider.strip().lower()
    if state.account_key and ":" in state.account_key:
        return state.account_key.split(":", 1)[0].strip().lower()
    return ""


class StreamingBarWidget(Static):
    """1-line live throughput bar shown directly above the composer hairline while streaming."""

    def __init__(self, *, theme: Theme, lang: LanguageBundle, mascot: MascotRenderer) -> None:
        Static.__init__(self, "", id="streaming-bar")
        self._app_theme = theme
        self._lang = lang
        self._mascot = mascot
        self._last_sig: tuple[object, ...] | None = None

    def apply_theme_and_lang(self, theme: Theme, lang: LanguageBundle) -> None:
        self._app_theme = theme
        self._lang = lang
        self._last_sig = None

    def sync_stream(
        self,
        state: PaneState,
        *,
        frame_idx: int,
        spinner: str,
        width: int = 80,
    ) -> None:
        if not state.streaming:
            if self._last_sig == ("hidden",):
                return
            self._last_sig = ("hidden",)
            self.remove_class("visible")
            self.update("")
            return
        del frame_idx
        theme = self._app_theme
        lang = self._lang
        provider_key = _resolve_provider_key(state)
        is_thinking = bool(state.live_thinking and not state.live_text)
        sig: tuple[object, ...] = (
            provider_key,
            spinner,
            is_thinking,
            round(state.live_tok_s, 1),
            tuple(state.live_spark[-8:]),
            width,
            theme.name,
            id(lang),
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig
        self.add_class("visible")
        line = Text("  ")
        if provider_key:
            p_icon, p_rgb = PROVIDERS.get(provider_key, ("●", theme.accent))
            line.append(f"{p_icon} ", style=rich_style(p_rgb))
        line.append(f"{spinner} ", style=rich_style(theme.accent_bright))
        if is_thinking:
            line.append(f"{lang.t('thinking')}…", style=rich_style(theme.accent))
        else:
            line.append(f"{lang.t('streaming')}…", style=rich_style(theme.accent))
            if state.live_tok_s > 0:
                tok_label = (
                    f"{state.live_tok_s:.1f}"
                    if state.live_tok_s < 1.0
                    else f"{state.live_tok_s:.0f}"
                )
                line.append(f" · {tok_label} tok/s", style=rich_style(theme.text_dim))
            if state.live_spark:
                line.append(
                    f" {sparkline(state.live_spark, width=8)}", style=rich_style(theme.accent_dim)
                )
        right = f"{lang.t('esc_stop')}  "
        gap = width - line.cell_len - cell_len(right)
        if gap >= 2:
            line.append(" " * gap)
            line.append(right, style=rich_style(theme.text_muted))
        else:
            line.append(f"   {lang.t('esc_stop')}", style=rich_style(theme.text_muted))
        self.update(line)


class StatusBarWidget(Static):
    """Single-source-of-truth bottom bar showing focused model(effort), project/temp/attach & toast."""

    def __init__(self, *, theme: Theme, lang: LanguageBundle) -> None:
        Static.__init__(self, "", id="status-bar")
        self._app_theme = theme
        self._lang = lang
        self._toast: str = ""
        self._toast_until: float = 0.0
        self._last_sig: tuple[object, ...] | None = None

    def apply_theme_and_lang(self, theme: Theme, lang: LanguageBundle) -> None:
        self._app_theme = theme
        self._lang = lang
        self._last_sig = None

    def set_toast(self, message: str, *, ttl: float = 4.5) -> None:
        self._toast = message
        self._toast_until = time.monotonic() + ttl
        self._last_sig = None

    def sync_status(
        self,
        state: PaneState,
        *,
        pane_count: int,
        focused_idx: int,
        width: int = 80,
        chord_prefix: str | None = None,
        swap_source_idx: int | None = None,
    ) -> None:
        theme = self._app_theme
        lang = self._lang
        provider_key = _resolve_provider_key(state)
        active_toast = self._toast if (self._toast and time.monotonic() < self._toast_until) else ""
        sig: tuple[object, ...] = (
            state.account_key,
            provider_key,
            state.model,
            state.effort,
            state.project_name,
            state.temporary,
            pane_count,
            focused_idx,
            len(state.pending_attachments),
            chord_prefix,
            swap_source_idx,
            state.editing_turn_index,
            state.pending_action,
            state.selected_turn_index,
            active_toast,
            width,
            theme.name,
            id(lang),
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig

        bar = Text("  ")

        label = state.model or provider_key
        if state.account_key and label:
            icon, p_rgb = PROVIDERS.get(provider_key, ("●", theme.accent))
            bar.append(f"{icon} ", style=rich_style(p_rgb))
            bar.append(label, style=rich_style(theme.text_dim))
            if state.effort:
                bar.append(f" ({state.effort})", style=rich_style(theme.text_muted))

            # Project shown ONLY when assigned
            if state.project_name:
                bar.append(f" · ◇ {state.project_name}", style=rich_style(theme.text_muted))

        # Temp badge shown ONLY when temporary
        if state.temporary:
            bar.append("  ◌ temp", style=rich_style(theme.warn))

        if pane_count > 1:
            bar.append(f"  [{focused_idx}/{pane_count}]", style=rich_style(theme.accent_dim))

        if state.pending_attachments:
            bar.append(f"  ▤ {len(state.pending_attachments)}", style=rich_style(theme.accent))

        if chord_prefix:
            bar.append(
                f"   {chord_prefix} → …",
                style=rich_style(theme.accent_bright, bold=True),
            )
        elif swap_source_idx is not None:
            bar.append(
                f"   {lang.t('panel_swap_badge', index=swap_source_idx)}",
                style=rich_style(theme.accent_bright, bold=True),
            )
        elif state.editing_turn_index is not None:
            bar.append(
                f"   {lang.t('edit_mode_badge', index=state.editing_turn_index)}",
                style=rich_style(theme.warn, bold=True),
            )
        elif state.pending_action:
            bar.append(
                f"   {lang.t('action_pending_select', action=state.pending_action)}",
                style=rich_style(theme.warn, bold=True),
            )
        elif state.selected_turn_index is not None:
            bar.append(
                f"   {lang.t('selection_badge', index=state.selected_turn_index)}",
                style=rich_style(theme.accent_bright),
            )
        elif active_toast:
            bar.append(f"   {active_toast}", style=rich_style(theme.accent_bright))
        else:
            right = "ctrl+b sidebar · /help  "
            gap = width - bar.cell_len - cell_len(right)
            if gap >= 3:
                bar.append(" " * gap)
                bar.append(right, style=rich_style(theme.text_muted))

        self.update(bar)
