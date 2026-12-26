"""Inline prompt composer with live /command, @atom, URL highlighting & atomic tag delete."""

from __future__ import annotations

import inspect
import re
from bisect import bisect_right
from collections.abc import Callable
from typing import Any

from rich.cells import cell_len
from rich.style import Style
from textual import events
from textual.message import Message
from textual.widgets import TextArea
from textual.widgets.text_area import TextAreaTheme

from ..commands.registry import is_valid_command_name
from ..commands.tags import atom_at_cursor, find_urls, revalidate_atoms
from ..markdown import _CODE_TOKEN_RE, _FENCE_RE
from ..shortcuts import terminal_key
from ..theme import Theme, rgb_hex

_NEWLINE_KEYS = {"shift+enter", "alt+enter", "meta+enter", "super+enter", "ctrl+j"}
_WORD_LEFT_KEYS = {"ctrl+backspace", "alt+backspace"}
_WORD_RIGHT_KEYS = {"ctrl+delete", "alt+delete"}
_COMPOSER_KEYS = (
    (_NEWLINE_KEYS - {"ctrl+j"})
    | _WORD_LEFT_KEYS
    | _WORD_RIGHT_KEYS
    | {
        "enter",
        "tab",
        "shift+tab",
        "up",
        "down",
        "left",
        "right",
        "backspace",
        "delete",
        "escape",
        "ctrl+v",
        "super+v",
    }
)

_INLINE_CODE_SPAN_RE = re.compile(r"`[^`\n]+`")
_CODE_TOKEN_KIND_MAP: dict[str, str] = {
    "comment": "code_comment",
    "string": "code_str",
    "number": "code_num",
    "keyword": "code_kw",
}
_MAX_HISTORY = 500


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
        on_paste_key: Callable[[], None] | None = None,
        on_tab_fallback: Callable[[bool], bool],
        on_up_down_fallback: Callable[[int], bool] | None = None,
        on_shortcut_key: Callable[[str], bool] | None = None,
        on_capture_key: Callable[[str], bool] | None = None,
        on_escape_key: Callable[[], bool] | None = None,
        on_voice_enter: Callable[[], bool] | None = None,
        chord_active_fn: Callable[[], bool] | None = None,
        placeholder: str = "",
    ) -> None:
        init_kwargs: dict[str, Any] = {
            "soft_wrap": True,
            "tab_behavior": "indent",
            "show_line_numbers": False,
            "placeholder": placeholder,
            "id": "composer",
        }
        if "highlight_cursor_line" in inspect.signature(TextArea.__init__).parameters:
            init_kwargs["highlight_cursor_line"] = False
        TextArea.__init__(self, "", **init_kwargs)
        self._app_theme = theme
        self._capabilities_fn = capabilities_fn
        self._picker_open_fn = picker_open_fn
        self._on_picker_key = on_picker_key
        self._on_copy_key = on_copy_key
        self._on_paste_key = on_paste_key
        self._on_tab_fallback = on_tab_fallback
        self._on_up_down_fallback = on_up_down_fallback
        self._on_shortcut_key = on_shortcut_key
        self._on_capture_key = on_capture_key
        self._on_escape_key = on_escape_key
        self._on_voice_enter = on_voice_enter
        self._chord_active_fn = chord_active_fn
        self._last_height = 1
        self._last_highlight_sig: tuple[object, ...] | None = None
        self._history: list[str] = []
        self._history_idx: int | None = None
        self._history_anchor_idx: int | None = None
        self._suppress_history_reset_text: str | None = None
        self.accepted_tag_raws: set[str] = set()
        self.apply_app_theme(theme)

    def apply_app_theme(self, theme: Theme) -> None:
        """Register and activate a TextAreaTheme matching `theme`."""
        self._app_theme = theme
        bg = rgb_hex(theme.bg_base) if theme.bg_base is not None else None
        code_bg = rgb_hex(theme.bg_code)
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
                "code_fence": Style(color=rgb_hex(theme.accent_dim), bgcolor=code_bg, bold=True),
                "code": Style(color=rgb_hex(theme.text), bgcolor=code_bg),
                "code_comment": Style(
                    color=rgb_hex(theme.text_muted), bgcolor=code_bg, italic=True
                ),
                "code_str": Style(color=rgb_hex(theme.ok), bgcolor=code_bg),
                "code_num": Style(color=rgb_hex(theme.warn), bgcolor=code_bg),
                "code_kw": Style(color=rgb_hex(theme.accent), bgcolor=code_bg, bold=True),
            },
        )
        self.styles.background = None
        self.styles.color = None
        self.register_theme(ta_theme)
        self.theme = ta_name
        if theme.bg_base is None:
            self.styles.background = None
        self._last_highlight_sig = None
        self._rebuild_highlights()
        self.refresh(layout=True)

    def cursor_offset_index(self) -> int:
        """Compute flat character index corresponding to `(row, col)` cursor location."""
        row, col = self.cursor_location
        doc = self.document
        line_count = doc.line_count
        limit = min(row, line_count)
        offset = sum(len(doc.get_line(i)) + 1 for i in range(limit))
        cur_len = len(doc.get_line(row)) if 0 <= row < line_count else 0
        return offset + min(col, cur_len)

    def set_cursor_from_offset(self, flat_index: int) -> None:
        """Move cursor cleanly to flat character offset."""
        doc = self.document
        line_count = doc.line_count
        if line_count <= 0:
            self.move_cursor((0, 0))
            return
        rem = max(0, flat_index)
        last_r = line_count - 1
        for r in range(line_count):
            ln_len = len(doc.get_line(r))
            if rem <= ln_len or r == last_r:
                self.move_cursor((r, min(rem, ln_len)))
                return
            rem -= ln_len + 1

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
        doc = self.document
        line_count = doc.line_count
        last_r = max(0, line_count - 1)

        def _to_loc(pos: int) -> tuple[int, int]:
            rem = max(0, pos)
            for r in range(line_count):
                ln_len = len(doc.get_line(r))
                if rem <= ln_len or r == last_r:
                    return (r, min(rem, ln_len))
                rem -= ln_len + 1
            return (0, 0)

        self.replace(
            insertion, _to_loc(start_offset), _to_loc(end_offset), maintain_selection_offset=False
        )
        self.set_cursor_from_offset(start_offset + len(insertion))
        text = self.text
        self._rebuild_highlights(text=text)
        self.post_message(self.InputChanged(text, self.cursor_offset_index()))

    def current_atoms(self) -> list[Any]:
        """Return currently intact accepted `@tag` atoms inside composer text."""
        if not self.accepted_tag_raws:
            return []
        return revalidate_atoms(self.text, self.accepted_tag_raws)

    def _span_to_row_ranges(
        self,
        start: int,
        end: int,
        name: str,
        row_starts: list[int],
        row_ends: list[int],
    ) -> None:
        if start >= end or not row_starts:
            return
        r = max(0, bisect_right(row_starts, start) - 1)
        n_rows = len(row_starts)
        while r < n_rows and row_starts[r] < end:
            row_start = row_starts[r]
            row_end = row_ends[r]
            ov_start = start if start > row_start else row_start
            ov_end = end if end < row_end else row_end
            if ov_start < ov_end:
                self._highlights[r].append((ov_start - row_start, ov_end - row_start, name))
            r += 1

    def _build_highlight_map(self, *, text: str | None = None) -> bool:
        if text is None:
            text = self.text
        if not text:
            if getattr(self, "_last_highlight_sig", None) == ("",):
                return False
            self._last_highlight_sig = ("",)
            self._line_cache.clear()
            self._highlights.clear()
            return True
        caps = self._capabilities_fn()
        sig: tuple[object, ...] = (
            text,
            caps,
            frozenset(self.accepted_tag_raws) if self.accepted_tag_raws else (),
            self._app_theme.name,
        )
        if sig == self._last_highlight_sig:
            return False
        self._last_highlight_sig = sig
        self._line_cache.clear()
        self._highlights.clear()

        raw_lines = text.split("\n")
        row_starts: list[int] = []
        row_ends: list[int] = []
        off = 0
        for ln in raw_lines:
            row_starts.append(off)
            end = off + len(ln)
            row_ends.append(end)
            off = end + 1

        is_slash_cmd = text.startswith("/")
        # 1. Valid `/` command + distinct argument color (reverts cleanly if invalid!)
        if is_slash_cmd:
            first_line = raw_lines[0]
            parts = first_line[1:].split(None, 1)
            if parts and is_valid_command_name(parts[0], capabilities=caps):
                cmd_end = 1 + len(parts[0])
                self._span_to_row_ranges(0, cmd_end, "cmd", row_starts, row_ends)
                if len(first_line) > cmd_end:
                    self._span_to_row_ranges(cmd_end, len(first_line), "arg", row_starts, row_ends)

        # 2. Accepted `@...` tag atoms
        atoms = (
            revalidate_atoms(text, self.accepted_tag_raws)
            if self.accepted_tag_raws and "@" in text
            else []
        )
        atom_ranges = [(a.start, a.end) for a in atoms]
        for atom in atoms:
            self._span_to_row_ranges(atom.start, atom.end, "tag", row_starts, row_ends)

        # 3. Fenced code blocks (```lang ... ```) and inline code (`...`) preserving all backticks
        in_fence = False
        fenced_rows: set[int] = set()
        if "```" in text or "~~~" in text:
            for r, ln in enumerate(raw_lines):
                if _FENCE_RE.match(ln):
                    if ln:
                        self._highlights[r].append((0, len(ln), "code_fence"))
                    in_fence = not in_fence
                    fenced_rows.add(r)
                    continue
                if in_fence:
                    fenced_rows.add(r)
                    pos = 0
                    row_hl = self._highlights[r]
                    for m in _CODE_TOKEN_RE.finditer(ln):
                        ms, me = m.start(), m.end()
                        if ms > pos:
                            row_hl.append((pos, ms, "code"))
                        row_hl.append((ms, me, _CODE_TOKEN_KIND_MAP.get(m.lastgroup or "", "code")))
                        pos = me
                    if pos < len(ln):
                        row_hl.append((pos, len(ln), "code"))

        if not is_slash_cmd and "`" in text:
            for r, row_start in enumerate(row_starts):
                if r in fenced_rows:
                    continue
                ln = raw_lines[r]
                if "`" not in ln:
                    continue
                row_hl = self._highlights[r]
                for m in _INLINE_CODE_SPAN_RE.finditer(ln):
                    abs_s = row_start + m.start()
                    abs_e = row_start + m.end()
                    if atom_ranges and any(abs_s < ae and abs_e > as_ for as_, ae in atom_ranges):
                        continue
                    row_hl.append((m.start(), m.end(), "code"))

        # 4. http(s):// URLs
        if "://" in text:
            for u_start, u_end in find_urls(text):
                self._span_to_row_ranges(u_start, u_end, "link", row_starts, row_ends)
        return True

    def _insert_normalized(self, text: str, start: tuple[int, int], end: tuple[int, int]) -> None:
        if self.read_only or not text:
            return
        clean = text.replace("\r\n", "\n").replace("\r", "\n")
        if not clean:
            return
        if result := self._replace_via_keyboard(clean, start, end):
            self.move_cursor(result.end_location)
        self.sync_height()
        self._rebuild_highlights()

    def paste_text(self, text: str) -> None:
        """Insert normalized clipboard text cleanly at the current cursor or selection."""
        self._insert_normalized(text, *self.selection)

    def insert_at_cursor(self, text: str) -> None:
        """Insert normalized text strictly at the current cursor location without altering existing text."""
        loc = self.cursor_location
        self._insert_normalized(text, loc, loc)

    def reset_input(self, *, clear_tags: bool = True) -> None:
        """Clear composer content, optional tag metadata, and shrink height cleanly to 1 row."""
        self.load_text("")
        if clear_tags:
            self.accepted_tag_raws.clear()
        self.sync_height()

    async def _on_paste(self, event: events.Paste) -> None:
        if self.read_only:
            return
        self.paste_text(event.text)
        self.focus()
        event.prevent_default()
        event.stop()

    def _rebuild_highlights(self, *, text: str | None = None) -> None:
        if self._build_highlight_map(text=text):
            self.refresh()

    async def _on_key(self, event: events.Key) -> None:
        key = terminal_key(event.key)

        if self._on_capture_key is not None and self._on_capture_key(key):
            event.prevent_default()
            event.stop()
            return

        if (
            self._chord_active_fn is not None
            and self._chord_active_fn()
            and self._on_shortcut_key is not None
        ):
            self._on_shortcut_key(key)
            event.prevent_default()
            event.stop()
            return

        # Esc while inline picker/autocomplete is open closes it cleanly before TextArea consumes it;
        # otherwise forward Esc to App's priority Esc stack (ephemeral card, pending action, selection, stop).
        if key == "escape":
            if self._picker_open_fn() and self._on_picker_key("escape"):
                event.prevent_default()
                event.stop()
                return
            if self._on_escape_key is not None and self._on_escape_key():
                event.prevent_default()
                event.stop()
                return

        # Standard Ctrl+A / Ctrl+C (and macOS Command+A / Command+C)
        if key in {"ctrl+a", "super+a"}:
            self.select_all()
            event.prevent_default()
            event.stop()
            return
        if key in {"ctrl+c", "super+c"}:
            self._on_copy_key()
            event.prevent_default()
            event.stop()
            return
        if key in {"ctrl+v", "super+v"}:
            if self._on_paste_key is not None:
                self._on_paste_key()
            else:
                self.paste_text(self.app.clipboard or "")
            event.prevent_default()
            event.stop()
            return

        if key in _WORD_LEFT_KEYS:
            self.action_delete_word_left()
            self._rebuild_highlights()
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

        if (
            self._on_shortcut_key is not None
            and key not in _COMPOSER_KEYS
            and self._on_shortcut_key(key)
        ):
            event.prevent_default()
            event.stop()
            return

        if key in _WORD_RIGHT_KEYS:
            self.action_delete_word_right()
            self._rebuild_highlights()
            event.prevent_default()
            event.stop()
            return

        if key.startswith(("alt+", "meta+", "super+")) and key not in _NEWLINE_KEYS:
            event.prevent_default()
            event.stop()
            return

        # Priority 1 for Tab & Enter/Up/Down: open inline completion / picker
        if (
            self._picker_open_fn()
            and key in {"tab", "enter", "up", "down"}
            and self._on_picker_key(key)
        ):
            event.prevent_default()
            event.stop()
            return

        # Tab/Shift+Tab outside picker -> turn selection only when empty/active, else indent text
        if key in {"tab", "shift+tab"}:
            if self._on_tab_fallback(key == "tab"):
                event.prevent_default()
                event.stop()
                return
            if key == "tab":
                self.insert("    ")
                self._rebuild_highlights()
                event.prevent_default()
                event.stop()
                return

        # Up/Down outside picker on single visual-line composer -> navigate active turn selection
        if (
            key in {"up", "down"}
            and "\n" not in self.text
            and self._visual_line_count() <= 1
            and self._on_up_down_fallback is not None
            and self._on_up_down_fallback(-1 if key == "up" else 1)
        ):
            event.prevent_default()
            event.stop()
            return

        # Up/Down input history navigation (previous submitted prompts and /commands)
        if key in {"up", "down"} and self._step_history(-1 if key == "up" else 1):
            event.prevent_default()
            event.stop()
            return

        if key in _NEWLINE_KEYS:
            self.insert("\n")
            self._rebuild_highlights()
            event.prevent_default()
            event.stop()
            return

        if key == "enter":
            if self._on_voice_enter is not None and self._on_voice_enter():
                event.prevent_default()
                event.stop()
                return
            text = self.text
            self.post_message(self.Submitted(text))
            event.prevent_default()
            event.stop()
            return

        await super()._on_key(event)

    def record_history(self, text: str) -> None:
        """Append non-empty prompt or slash command to input history (deduping consecutive)."""
        stripped = text.strip()
        if not stripped:
            return
        if not self._history or self._history[-1] != stripped:
            self._history.append(stripped)
            if len(self._history) > _MAX_HISTORY:
                del self._history[: len(self._history) - _MAX_HISTORY]
        self._history_idx = None
        self._history_anchor_idx = None

    def _apply_history_text(self, value: str) -> None:
        self._suppress_history_reset_text = value
        self.load_text(value)
        self.set_cursor_from_offset(len(value))
        self.sync_height()
        self._rebuild_highlights()

    def _step_history(self, delta: int) -> bool:
        if not self._history:
            return False
        row, _col = self.cursor_location
        line_count = max(1, self.document.line_count)

        # Active history browsing requires unmodified history text; custom/edited text blocks Up/Down
        if self._history_idx is not None:
            if delta < 0:
                if row > 0:
                    return False
                if self._history_idx > 0:
                    self._history_idx -= 1
                self._history_anchor_idx = self._history_idx
                self._apply_history_text(self._history[self._history_idx])
                return True
            if row < line_count - 1:
                return False
            if self._history_idx < len(self._history) - 1:
                self._history_idx += 1
                self._history_anchor_idx = self._history_idx
                self._apply_history_text(self._history[self._history_idx])
            else:
                self._history_idx = None
                self._history_anchor_idx = None
                self._apply_history_text("")
            return True

        # Not currently on an unmodified history entry: allow only when input is completely empty
        if self.text != "":
            return False

        anchor = self._history_anchor_idx
        if delta < 0:
            target = max(0, anchor - 1) if anchor is not None else len(self._history) - 1
            self._history_idx = target
            self._history_anchor_idx = target
            self._apply_history_text(self._history[target])
            return True

        if anchor is not None and anchor < len(self._history) - 1:
            target = anchor + 1
            self._history_idx = target
            self._history_anchor_idx = target
            self._apply_history_text(self._history[target])
            return True
        self._history_anchor_idx = None
        return False

    def _visual_line_count(self, *, max_lines: int | None = None) -> int:
        avail_w = max(10, self.size.width or 76)
        doc = self.document
        line_count = doc.line_count
        if line_count <= 0:
            return 1
        total = 0
        for r in range(line_count):
            ln = doc.get_line(r)
            w = max(1, cell_len(ln) + 1)
            total += (w + avail_w - 1) // avail_w
            if max_lines is not None and total >= max_lines:
                return max_lines
        return max(1, total)

    def sync_height(self) -> None:
        """Grow composer height 1..4 lines on soft wrap or newlines; scroll beyond 4 lines."""
        target = self._visual_line_count(max_lines=4)
        if target != self._last_height:
            self._last_height = target
            self.styles.height = target
            if self.parent is not None:
                self.parent.refresh(layout=True)

    def on_resize(self, event: events.Resize) -> None:
        del event
        self.sync_height()

    def _on_text_area_changed(self, event: TextArea.Changed) -> None:
        del event
        text = self.text
        if self._suppress_history_reset_text is not None and (
            text == self._suppress_history_reset_text
        ):
            self._suppress_history_reset_text = None
            self.sync_height()
            self._rebuild_highlights(text=text)
            return
        self._suppress_history_reset_text = None
        if self._history_idx is not None:
            self._history_anchor_idx = self._history_idx
            self._history_idx = None
        self.sync_height()
        self._rebuild_highlights(text=text)
        self.post_message(self.InputChanged(text, self.cursor_offset_index()))
