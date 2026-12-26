"""Live streaming strip and single-source-of-truth whisper status/notification bar."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.text import Text
from textual.widgets import Static

from ..lang import LanguageBundle
from ..mascot import MascotRenderer
from ..state import PaneState
from ..theme import PROVIDERS, Theme, rich_style, sparkline

if TYPE_CHECKING:
    from ..audio import VoiceSnapshot

_VOICE_GLYPHS = ("▁", "▂", "▃", "▄", "▅", "▆", "▇", "█")
_DAEMON_DOT_SPECS: dict[str, tuple[str, str]] = {
    "active": ("●", "ok"),
    "sleep": ("○", "text_muted"),
    "waking": ("●", "warn"),
    "updating": ("●", "warn"),
    "disconnected": ("●", "err"),
}


def _format_voice_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def _tone_bar_style(theme: Theme, level: float, tone: float):  # type: ignore[no-untyped-def]
    if level < 0.08:
        return rich_style(theme.text_muted)
    if level >= 0.78:
        return rich_style(theme.err, bold=True)
    if level >= 0.56:
        return rich_style(theme.warn if tone >= 0.45 else theme.accent_bright, bold=True)
    if tone >= 0.50:
        return rich_style(theme.ok)
    if tone >= 0.22:
        return rich_style(theme.accent_bright)
    return rich_style(theme.accent_dim)


def _tail_fit(text: str, max_cols: int) -> str:
    """Keep a single-line tail of `text` fitting within `max_cols` terminal cells."""
    clean = " ".join(text.splitlines()).strip()
    if cell_len(clean) <= max_cols:
        return clean
    if max_cols <= 1:
        return clean[-1:] if max_cols == 1 else ""
    acc: list[str] = []
    used = 1
    for ch in reversed(clean):
        w = cell_len(ch)
        if used + w > max_cols:
            break
        acc.append(ch)
        used += w
    return "…" + "".join(reversed(acc))


def _append_right_hint(line: Text, *, width: int, right: str, style: object) -> None:
    gap = width - line.cell_len - cell_len(right)
    if gap >= 2:
        line.append(" " * gap)
        line.append(right, style=style)  # type: ignore[arg-type]
    else:
        line.append(f"   {right.strip()}", style=style)  # type: ignore[arg-type]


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
        voice: VoiceSnapshot | None = None,
    ) -> None:
        if voice is not None and voice.state != "idle":
            theme = self._app_theme
            lang = self._lang
            bars_sig = tuple(
                (max(0, min(7, int(lvl * 7.99))), max(0, int(tone * 4.99)))
                for lvl, tone in voice.bars
            )
            elapsed_sec = int(voice.elapsed_seconds)
            pulse = (frame_idx // 3) % 2 if voice.state == "recording" else 0
            sig: tuple[object, ...] = (
                "voice",
                voice.state,
                voice.mode,
                voice.provider,
                voice.account_label,
                voice.is_auto_account,
                voice.language,
                elapsed_sec,
                voice.max_duration_seconds,
                bars_sig,
                voice.partial_text,
                pulse,
                spinner if voice.state != "recording" else "",
                width,
                theme.name,
                id(lang),
            )
            if sig == self._last_sig:
                return
            self._last_sig = sig
            self.add_class("visible")

            line = Text("  ")
            if voice.state == "recording":
                dot = "◉ " if pulse == 0 else "● "
                line.append(dot, style=rich_style(theme.err, bold=True))
            else:
                line.append(f"{spinner} ", style=rich_style(theme.accent_bright))

            if voice.provider:
                p_icon, p_rgb = PROVIDERS.get(voice.provider.lower(), ("●", theme.accent))
                line.append(f"{p_icon} ", style=rich_style(p_rgb))
            acc_tag = voice.provider if voice.is_auto_account else voice.account_label
            if acc_tag:
                if voice.language:
                    line.append(f"{acc_tag}({voice.language}) ", style=rich_style(theme.text_dim))
                else:
                    line.append(f"{acc_tag} ", style=rich_style(theme.text_dim))

            if voice.state == "recording":
                near_limit = (
                    voice.max_duration_seconds is not None
                    and (voice.max_duration_seconds - voice.elapsed_seconds) <= 15.0
                )
                line.append(
                    f"{_format_voice_duration(voice.elapsed_seconds)} ",
                    style=rich_style(theme.warn if near_limit else theme.text),
                )
                for lvl, tone in voice.bars:
                    idx = max(0, min(7, int(lvl * 7.99)))
                    line.append(_VOICE_GLYPHS[idx], style=_tone_bar_style(theme, lvl, tone))
                line.append(" ")
                partial = voice.partial_text.strip()
                status_text = partial if partial else lang.t("voice_listening")
                right = f"{lang.t('voice_hint_recording')}  "
            elif voice.state == "starting":
                status_text = lang.t("voice_starting")
                right = f"{lang.t('voice_hint_transcribing')}  "
            else:
                if voice.mode == "file" and voice.partial_text:
                    status_text = lang.t("voice_transcribing_file", path=voice.partial_text)
                else:
                    status_text = lang.t("voice_transcribing")
                right = f"{lang.t('voice_hint_transcribing')}  "

            max_status_cols = max(8, width - line.cell_len - cell_len(right) - 2)
            status_text = _tail_fit(status_text, max_status_cols)
            line.append(
                status_text,
                style=rich_style(
                    theme.text
                    if (voice.partial_text and voice.state == "recording")
                    else theme.accent
                ),
            )
            _append_right_hint(line, width=width, right=right, style=rich_style(theme.text_muted))
            self.update(line)
            return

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
            len(state.live_spark),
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
        _append_right_hint(
            line,
            width=width,
            right=f"{lang.t('esc_stop')}  ",
            style=rich_style(theme.text_muted),
        )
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
        daemon_state: str = "active",
        backend_version: str | None = None,
    ) -> None:
        del backend_version
        theme = self._app_theme
        lang = self._lang
        provider_key = _resolve_provider_key(state)
        if self._toast:
            if time.monotonic() < self._toast_until:
                active_toast = self._toast
            else:
                self._toast = ""
                active_toast = ""
        else:
            active_toast = ""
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
            daemon_state,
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

        dot_glyph, dot_attr = _DAEMON_DOT_SPECS.get(daemon_state, ("●", "warn"))
        dot_color = getattr(theme, dot_attr)
        show_hint = not (
            chord_prefix
            or swap_source_idx is not None
            or state.editing_turn_index is not None
            or state.pending_action
            or state.selected_turn_index is not None
            or active_toast
        )
        hint_text = "ctrl+b sidebar · /help  ·  " if show_hint else ""
        ver_label = "daemon "
        right_width = cell_len(hint_text) + cell_len(ver_label) + 3
        gap = width - bar.cell_len - right_width
        if gap >= 2:
            bar.append(" " * gap)
            if hint_text:
                bar.append(hint_text, style=rich_style(theme.text_muted))
            if ver_label:
                bar.append(ver_label, style=rich_style(theme.text_muted))
            bar.append(f"{dot_glyph}  ", style=rich_style(dot_color))
        elif width - bar.cell_len >= cell_len(ver_label) + 3:
            bar.append(" " * (width - bar.cell_len - cell_len(ver_label) - 3))
            if ver_label:
                bar.append(ver_label, style=rich_style(theme.text_muted))
            bar.append(f"{dot_glyph}  ", style=rich_style(dot_color))
        elif width - bar.cell_len >= 3:
            bar.append(" " * (width - bar.cell_len - 3))
            bar.append(f"{dot_glyph}  ", style=rich_style(dot_color))

        self.update(bar)
