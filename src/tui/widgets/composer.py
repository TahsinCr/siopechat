"""Inline prompt composer with live /command, @atom, URL highlighting & atomic tag delete."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from rich.style import Style
from textual import events
from textual.message import Message
from textual.widgets import TextArea
from textual.widgets.text_area import TextAreaTheme

from ..commands.registry import is_valid_command_name
from ..commands.tags import atom_at_cursor, find_urls, revalidate_atoms
from ..theme import Theme, rgb_hex


class ComposerWidget(TextArea):
    """Fixed bottom multiline prompt input matching tui_preview aesthetics."""

    class Submitted(Message):
        """Emitted when user presses Enter (outside autocomplete accept)."""

        def __init__(self, text: str) -> None:
            Message.__init__(self)
            self.text = text

    class InputChanged(Message):
        """Emitted whenever composer text or cursor position changes."""

        def __init__(self, text: str, cursor_index: int) -> None:
            Message.__init__(self)
            self.text = text
            self.cursor_index = cursor_index

    def __init__(
        self,
        *,
        theme: Theme,
        capabilities_fn: Callable[[], tuple[str, ...] | None],
        picker_open_fn: Callable[[], bool],
        on_picker_key: Callable[[str], bool],
        on_copy_key: Callable[[], None],
        on_tab_fallback: Callable[[bool], bool],
        on_up_down_fallback: Callable[[int], bool] | None = None,
        on_shortcut_key: Callable[[str], bool] | None = None,
        on_capture_key: Callable[[str], bool] | None = None,
        placeholder: str = "",
    ) -> None:
        TextArea.__init__(
            self,
            "",
            soft_wrap=True,
            tab_behavior="focus",
            show_line_numbers=False,
            highlight_cursor_line=False,
            placeholder=placeholder,
            id="composer",
        )
        self._app_theme = theme
        self._capabilities_fn = capabilities_fn
        self._picker_open_fn = picker_open_fn
        self._on_picker_key = on_picker_key
        self._on_copy_key = on_copy_key
        self._on_tab_fallback = on_tab_fallback
        self._on_up_down_fallback = on_up_down_fallback
        self._on_shortcut_key = on_shortcut_key
        self._on_capture_key = on_capture_key
        self._last_esc_prefix_t = 0.0
        self.accepted_tag_raws: set[str] = set()
        self.apply_app_theme(theme)

    def apply_app_theme(self, theme: Theme) -> None:
        """Register and activate a TextAreaTheme matching `theme`."""
        self._app_theme = theme
        bg = rgb_hex(theme.bg_base) if theme.bg_base is not None else None
        ta_name = f"siopechat_live_{theme.name}"
        ta_theme = TextAreaTheme(
            name=ta_name,
            base_style=Style(color=rgb_hex(theme.text), bgcolor=bg),
            cursor_style=Style(
                color=rgb_hex(theme.bg_base, "#0d0b14"), bgcolor=rgb_hex(theme.accent_bright)
            ),
            selection_style=Style(color=rgb_hex(theme.text), bgcolor=rgb_hex(theme.bg_select)),
            syntax_styles={
                "cmd": Style(color=rgb_hex(theme.accent_bright), bold=True),
                "arg": Style(color=rgb_hex(theme.warn)),
                "tag": Style(color=rgb_hex(theme.tag), bold=True),
                "link": Style(color=rgb_hex(theme.link), underline=True),
            },
        )
        self.styles.background = None
        self.styles.color = None
        self.register_theme(ta_theme)
        self.theme = ta_name
        if theme.bg_base is None:
            self.styles.background = None
        self._rebuild_highlights()
        self.refresh(layout=True)

    def cursor_offset_index(self) -> int:
        """Compute flat character index corresponding to `(row, col)` cursor location."""
        row, col = self.cursor_location
        lines = self.text.split("\n")
        offset = sum(len(lines[i]) + 1 for i in range(min(row, len(lines))))
        return min(len(self.text), offset + col)

    def set_cursor_from_offset(self, flat_index: int) -> None:
        """Move cursor cleanly to flat character offset."""
        clamped = max(0, min(flat_index, len(self.text)))
        lines = self.text.split("\n")
        rem = clamped
        for r, ln in enumerate(lines):
            if rem <= len(ln) or r == len(lines) - 1:
                self.move_cursor((r, min(rem, len(ln))))
                return
            rem -= len(ln) + 1

    def accept_completion(
        self,
        start_offset: int,
        end_offset: int,
        insertion: str,
        *,
        is_tag: bool = False,
        tag_raw: str | None = None,
    ) -> None:
        """Replace slice `[start_offset, end_offset]` with completed `/` command or `@` tag atom."""
        if is_tag and tag_raw:
            self.accepted_tag_raws.add(tag_raw)
        lines = self.text.split("\n")

        def _to_loc(pos: int) -> tuple[int, int]:
            rem = pos
            for r, ln in enumerate(lines):
                if rem <= len(ln) or r == len(lines) - 1:
                    return (r, min(rem, len(ln)))
                rem -= len(ln) + 1
            return (0, 0)

        self.replace(
            insertion, _to_loc(start_offset), _to_loc(end_offset), maintain_selection_offset=False
        )
        self.set_cursor_from_offset(start_offset + len(insertion))
        self._rebuild_highlights()
        self.post_message(self.InputChanged(self.text, self.cursor_offset_index()))

    def current_atoms(self) -> list[Any]:
        """Return currently intact accepted `@tag` atoms inside composer text."""
        return revalidate_atoms(self.text, self.accepted_tag_raws)

    def _span_to_row_ranges(
        self,
        start: int,
        end: int,
        name: str,
        row_spans: list[tuple[int, int]],
    ) -> None:
        for r, (row_start, row_end) in enumerate(row_spans):
            ov_start = max(start, row_start)
            ov_end = min(end, row_end)
            if ov_start < ov_end:
                self._highlights[r].append((ov_start - row_start, ov_end - row_start, name))

    def _build_highlight_map(self) -> None:
        self._line_cache.clear()
        self._highlights.clear()
        text = self.text
        if not text:
            return

        row_spans: list[tuple[int, int]] = []
        off = 0
        for ln in text.split("\n"):
            row_spans.append((off, off + len(ln)))
            off += len(ln) + 1

        caps = self._capabilities_fn()
        # 1. Valid `/` command + distinct argument color (reverts cleanly if invalid!)
        if text.startswith("/"):
            first_line = text.split("\n", 1)[0]
            parts = first_line[1:].split(None, 1)
            if parts and is_valid_command_name(parts[0], capabilities=caps):
                cmd_end = 1 + len(parts[0])
                self._span_to_row_ranges(0, cmd_end, "cmd", row_spans)
                if len(first_line) > cmd_end:
                    self._span_to_row_ranges(cmd_end, len(first_line), "arg", row_spans)

        # 2. Accepted `@...` tag atoms
        for atom in self.current_atoms():
            self._span_to_row_ranges(atom.start, atom.end, "tag", row_spans)

        # 3. http(s):// URLs
        for u_start, u_end in find_urls(text):
            self._span_to_row_ranges(u_start, u_end, "link", row_spans)

    def _rebuild_highlights(self) -> None:
        self._build_highlight_map()
        self.refresh()

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        now = time.monotonic()

        if self._on_capture_key is not None and self._on_capture_key(key):
            event.prevent_default()
            event.stop()
            return

        # Guard against terminals that split Alt+<digit/arrow> into Escape + <key> within ~80ms
        if (
            self._on_shortcut_key is not None
            and (now - self._last_esc_prefix_t) <= 0.08
            and key
            in {
                "1",
                "2",
                "3",
                "4",
                "5",
                "6",
                "7",
                "8",
                "9",
                "up",
                "down",
                "left",
                "right",
                "z",
            }
        ):
            self._last_esc_prefix_t = 0.0
            if self._on_shortcut_key(f"alt+{key}"):
                event.prevent_default()
                event.stop()
                return

        if key == "escape":
            self._last_esc_prefix_t = now

        # Esc while inline picker/autocomplete is open closes it cleanly before TextArea consumes it
        if key == "escape" and self._picker_open_fn():
            if self._on_picker_key("escape"):
                event.prevent_default()
                event.stop()
                return

        # Standard Ctrl+A / Ctrl+C / Ctrl+V
        if key == "ctrl+a":
            self.select_all()
            event.prevent_default()
            event.stop()
            return
        if key == "ctrl+c":
            self._on_copy_key()
            event.prevent_default()
            event.stop()
            return

        # Atomic `@tag` deletion on Backspace/Delete anywhere inside an accepted atom
        if key in {"backspace", "delete"}:
            cursor = self.cursor_offset_index()
            atom = atom_at_cursor(
                self.current_atoms(), cursor, deleting_backward=(key == "backspace")
            )
            if atom is not None:
                self.accepted_tag_raws.discard(atom.raw)
                self.accept_completion(atom.start, atom.end, "", is_tag=False)
                event.prevent_default()
                event.stop()
                return

        # User-customizable & pane-navigation shortcuts remain active at ALL times (even during autocomplete)
        if (
            self._on_shortcut_key is not None
            and key
            not in {
                "enter",
                "shift+enter",
                "alt+enter",
                "tab",
                "shift+tab",
                "up",
                "down",
                "left",
                "right",
                "backspace",
                "delete",
                "ctrl+a",
                "ctrl+c",
                "ctrl+v",
                "escape",
            }
            and self._on_shortcut_key(key)
        ):
            event.prevent_default()
            event.stop()
            return

        # Never leak Alt/Meta+<digit> or <arrow> into the text input even if unbound
        if key.startswith(("alt+", "meta+")) and key.split("+", 1)[1] in {
            "1",
            "2",
            "3",
            "4",
            "5",
            "6",
            "7",
            "8",
            "9",
            "up",
            "down",
            "left",
            "right",
        }:
            event.prevent_default()
            event.stop()
            return

        # Priority 1 for Tab & Enter/Up/Down: open inline completion / picker
        if self._picker_open_fn() and key in {"tab", "enter", "up", "down"}:
            if self._on_picker_key(key):
                event.prevent_default()
                event.stop()
                return

        # Tab/Shift+Tab outside picker -> delegate to Response Selection Mode
        if key in {"tab", "shift+tab"}:
            if self._on_tab_fallback(key == "tab"):
                event.prevent_default()
                event.stop()
                return

        # Up/Down outside picker on single-line composer -> navigate active turn selection
        if (
            key in {"up", "down"}
            and "\n" not in self.text
            and self._on_up_down_fallback is not None
            and self._on_up_down_fallback(-1 if key == "up" else 1)
        ):
            event.prevent_default()
            event.stop()
            return

        # Newline via Shift+Enter or Alt+Enter; plain Enter submits
        if key in {"shift+enter", "alt+enter"}:
            self.insert("\n")
            self._rebuild_highlights()
            event.prevent_default()
            event.stop()
            return

        if key == "enter":
            text = self.text
            self.post_message(self.Submitted(text))
            event.prevent_default()
            event.stop()
            return

        await super()._on_key(event)

    def _on_text_area_changed(self, event: TextArea.Changed) -> None:
        del event
        # Adjust height dynamically 1..4 lines cleanly
        line_count = max(1, min(4, len(self.text.splitlines()) or 1))
        self.styles.height = line_count
        self._rebuild_highlights()
        self.post_message(self.InputChanged(self.text, self.cursor_offset_index()))
