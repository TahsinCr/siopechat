"""Individual split chat pane widget with mascot welcome, turns, selection, and ephemeral cards."""

from __future__ import annotations

import textwrap
from bisect import bisect_right

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from siopechat_backend import MessageRecord
from textual import events
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Size
from textual.message import Message
from textual.selection import Selection
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Static

from ..lang import LanguageBundle
from ..markdown import (
    indent_lines,
    render_ephemeral_card_lines,
    render_turn_pair_lines,
    render_turn_prompt_lines,
)
from ..mascot import MascotRenderer
from ..state import PaneState
from ..theme import PROVIDERS, Theme, rich_style


class ChatBodyView(Widget):
    """Virtualized line viewport: O(1) updates and O(visible_rows) rendering instead of Static."""

    DEFAULT_CSS = """
    ChatBodyView {
        width: 1fr;
        height: auto;
    }
    """

    can_focus = False
    allow_select = True

    def __init__(self, *, classes: str = "pane-body") -> None:
        Widget.__init__(self, classes=classes)
        self._lines: list[Text] = []
        self._content_width: int = 1
        self._strip_cache: dict[tuple[int, int], Strip] = {}
        self._plain_cache: str | None = None

    def set_lines(self, lines: list[Text], *, width: int = 1, keep_prefix: int = 0) -> None:
        old_len = len(self._lines)
        old_w = self._content_width
        self._lines = lines
        self._content_width = max(1, width)
        if keep_prefix and self._content_width == old_w:
            self._strip_cache = {
                key: strip for key, strip in self._strip_cache.items() if key[0] < keep_prefix
            }
        else:
            self._strip_cache.clear()
        self._plain_cache = None
        need_layout = len(lines) != old_len or self._content_width != old_w
        self.refresh(layout=need_layout)

    def get_content_width(self, container: Size, viewport: Size) -> int:
        del container, viewport
        return self._content_width

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        del container, viewport, width
        return max(1, len(self._lines))

    def render_line(self, y: int) -> Strip:
        width = max(1, self.size.width or self._content_width)
        base_style = self.rich_style
        if y < 0 or y >= len(self._lines):
            return Strip.blank(width, base_style)

        cache_key = (y, width)
        strip = self._strip_cache.get(cache_key)
        if strip is None:
            if len(self._strip_cache) > 512:
                self._strip_cache.clear()
            line = self._lines[y]
            console = self.app.console
            options = console.options.update_width(width)
            rendered = console.render_lines(
                line, options, style=base_style, pad=False, new_lines=False
            )
            segs = rendered[0] if rendered else [Segment(" " * width, base_style)]
            strip = Strip(segs).adjust_cell_length(width, base_style).apply_offsets(0, y)
            self._strip_cache[cache_key] = strip

        selection = self.text_selection
        if selection is not None:
            span = selection.get_span(y)
            if span is not None:
                start, end = span
                sel_style = self.screen.get_component_rich_style("screen--selection")
                if end == -1:
                    end = width
                start = max(0, min(start, width))
                end = max(start, min(end, width))
                if end > start:
                    sel_bg = sel_style.bgcolor
                    overlay = Style(bgcolor=sel_bg) if sel_bg is not None else sel_style
                    cropped = strip.crop(start, end)
                    sel_segs = [
                        Segment(
                            seg.text,
                            (seg.style + overlay) if seg.style else overlay,
                            seg.control,
                        )
                        for seg in cropped._segments
                    ]
                    parts: list[Strip] = []
                    if start > 0:
                        parts.append(strip.crop(0, start))
                    parts.append(Strip(sel_segs, cropped.cell_length))
                    if end < width:
                        parts.append(strip.crop(end, width))
                    strip = Strip.join(parts)
        return strip

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        if not self._lines:
            return None
        if self._plain_cache is None:
            self._plain_cache = "\n".join(ln.plain for ln in self._lines)
        return selection.extract(self._plain_cache), "\n"

    def render(self) -> Text:
        return Text("\n").join(self._lines)


class TurnMinimap(Widget):
    """Fixed, non-scrolling left gutter displaying one `▮` tick per user turn."""

    DEFAULT_CSS = """
    TurnMinimap {
        width: 2;
        height: 100%;
    }
    """

    can_focus = False

    class TurnClicked(Message):
        """Emitted when user clicks a turn tick in the minimap."""

        def __init__(self, turn_index: int) -> None:
            Message.__init__(self)
            self.turn_index = turn_index

    def __init__(self) -> None:
        Widget.__init__(self)
        self._turn_offsets: list[int] = []
        self._active_turn_idx: int | None = None
        self._selected_turn_idx: int | None = None
        self._theme: Theme | None = None
        self._viewport_h: int = 0
        self._active_style = rich_style((215, 135, 255), bold=True)
        self._dim_style = rich_style((105, 70, 145))

    def configure(
        self,
        turn_offsets: list[int],
        *,
        viewport_h: int,
        active_turn_idx: int | None,
        theme: Theme,
    ) -> None:
        viewport_h = max(0, viewport_h)
        if (
            turn_offsets == self._turn_offsets
            and viewport_h == self._viewport_h
            and active_turn_idx == self._selected_turn_idx
            and theme is self._theme
        ):
            self.display = self.minimap_geometry() is not None
            return
        self._turn_offsets = turn_offsets
        self._viewport_h = viewport_h
        self._selected_turn_idx = active_turn_idx
        self._theme = theme
        self._active_turn_idx = active_turn_idx
        self._active_style = rich_style(theme.accent_bright, bold=True)
        self._dim_style = rich_style(theme.accent_dim)
        self.display = self.minimap_geometry() is not None
        self.refresh()

    def minimap_geometry(self) -> tuple[int, int] | None:
        """Return (start_row, count) when ticks fit vertically in viewport, else None."""
        count = len(self._turn_offsets)
        h = self.size.height if self.size.height > 0 else self._viewport_h
        if count <= 0 or h <= 2 or count > h - 2:
            return None
        start_row = (h - count) // 2
        return start_row, count

    def update_active_turn_for_scroll(
        self, scroll_y: float, *, selected_turn_index: int | None
    ) -> bool:
        if not self._turn_offsets:
            new_idx = None
        elif selected_turn_index is not None and 0 <= selected_turn_index < len(self._turn_offsets):
            new_idx = selected_turn_index
        else:
            y_pos = int(round(scroll_y)) + 2
            new_idx = max(0, bisect_right(self._turn_offsets, y_pos) - 1)
        changed = new_idx != self._active_turn_idx
        self._active_turn_idx = new_idx
        if changed:
            self.refresh()
        return changed

    def render_line(self, y: int) -> Strip:
        base_style = self.rich_style
        geom = self.minimap_geometry()
        if geom is not None:
            start_row, count = geom
            if start_row <= y < start_row + count:
                turn_i = y - start_row
                tick_style = (
                    self._active_style if turn_i == self._active_turn_idx else self._dim_style
                )
                return Strip([Segment(" ", base_style), Segment("▮", tick_style)])
        return Strip.blank(2, base_style)

    async def on_click(self, event: events.Click) -> None:
        geom = self.minimap_geometry()
        if geom is None:
            return
        start_row, count = geom
        if start_row <= event.y < start_row + count:
            event.stop()
            self.post_message(self.TurnClicked(event.y - start_row))

    async def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        pane = self.parent.parent if self.parent is not None else None
        if isinstance(pane, ChatPaneView):
            event.stop()
            pane._scroller.scroll_up(animate=False)

    async def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        pane = self.parent.parent if self.parent is not None else None
        if isinstance(pane, ChatPaneView):
            event.stop()
            pane._scroller.scroll_down(animate=False)


class _PaneScroller(VerticalScroll):
    """Scrollable chat body container that notifies its parent pane on scroll."""

    can_focus = False

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        parent = self.parent
        pane = parent.parent if parent is not None else None
        if isinstance(pane, ChatPaneView):
            pane._on_scroller_y_changed(new_value)


TurnCache = dict[
    tuple[object, ...],
    tuple[MessageRecord | None, list[MessageRecord], list[Text]],
]


def build_turn_cache_key(
    idx: int,
    u_msg: MessageRecord | None,
    ai_msgs: list[MessageRecord],
    *,
    col_width: int,
    left_pad: int,
    theme_name: str,
    provider: str,
    selected: bool,
    collapse_prompts: bool,
    show_thinking: bool,
) -> tuple[object, ...]:
    return (
        idx,
        id(u_msg),
        tuple(map(id, ai_msgs)),
        col_width,
        left_pad,
        theme_name,
        provider,
        selected,
        collapse_prompts,
        show_thinking,
    )


def precompute_turns_for_pane(
    turns: list[tuple[MessageRecord | None, list[MessageRecord]]],
    *,
    col_width: int,
    left_pad: int,
    theme: Theme,
    provider: str,
    collapse_prompts: bool,
    show_thinking: bool,
    thinking_label: str,
    expand_hint: str,
    collapse_hint: str,
    indices: list[int] | None = None,
    selected_turn_index: int | None = None,
) -> TurnCache:
    """Pure-Python turn rendering helper safe to execute inside asyncio.to_thread."""
    cache: TurnCache = {}
    target_indices = indices if indices is not None else list(range(len(turns)))
    for idx in target_indices:
        u_msg, ai_msgs = turns[idx]
        is_sel = selected_turn_index == idx
        key = build_turn_cache_key(
            idx,
            u_msg,
            ai_msgs,
            col_width=col_width,
            left_pad=left_pad,
            theme_name=theme.name,
            provider=provider,
            selected=is_sel,
            collapse_prompts=collapse_prompts,
            show_thinking=show_thinking,
        )
        turn_lines = render_turn_pair_lines(
            idx,
            u_msg,
            ai_msgs,
            col_width,
            theme,
            provider=provider,
            selected=is_sel,
            collapse_prompts=collapse_prompts,
            show_thinking=show_thinking,
            thinking_label=thinking_label,
            expand_hint=expand_hint,
            collapse_hint=collapse_hint,
        )
        cache[key] = (u_msg, ai_msgs, indent_lines(turn_lines, left_pad))
    return cache


class ChatPaneView(Vertical):
    """Scrollable viewport displaying mascot, turn history, streaming text, or temporary cards."""

    can_focus = False

    class PaneClicked(Message):
        """Emitted when user clicks inside a split pane to transfer focus."""

        def __init__(self, pane_id: str) -> None:
            Message.__init__(self)
            self.pane_id = pane_id

    def __init__(
        self,
        pane_id: str,
        *,
        theme: Theme,
        lang: LanguageBundle,
        mascot: MascotRenderer,
        show_thinking: bool = False,
    ) -> None:
        Vertical.__init__(self, id=f"pane-{pane_id}")
        self.pane_id = pane_id
        self._app_theme = theme
        self._lang = lang
        self._mascot = mascot
        self._show_thinking = show_thinking
        self._header = Static("", classes="pane-mini-hdr")
        self._minimap = TurnMinimap()
        self._body = ChatBodyView(classes="pane-body")
        self._scroller = _PaneScroller()
        self._turn_cache: TurnCache = {}
        self._last_turn_lines: dict[int, list[Text]] = {}
        self._defer_uncached_turns: bool = False
        self._deferred_turn_indices: set[int] = set()
        self._last_state: PaneState | None = None
        self._last_body_sig: tuple[object, ...] | None = None
        self._stream_prefix_sig: tuple[object, ...] | None = None
        self._stream_prompt_lines: list[Text] = []
        self._header_sig: tuple[object, ...] | None = None
        self._message_snapshot: tuple[MessageRecord, ...] = ()
        self._turns: list[tuple[MessageRecord | None, list[MessageRecord]]] = []
        self._last_chat_id: str | None = None
        self._cache_chat_id: str | None = None
        self._last_msg_count: int = 0
        self._last_turn_offsets: list[int] = []
        self._last_selected_turn_index: int | None = None
        self._target_size: tuple[int, int] | None = None
        self._has_top_border: bool = False
        self._restored_scroll: tuple[bool, float, float] | None = None
        self._follow_bottom: bool = True
        self._programmatic_scroll: bool = False
        self._frame_idx = 0

    def compose(self):
        yield self._header
        with Horizontal(classes="pane-split-row"):
            yield self._minimap
            with self._scroller:
                yield self._body

    def scroll_home(self, *, animate: bool = True) -> None:
        self._scroller.scroll_home(animate=animate)

    def scroll_end(self, *, animate: bool = True) -> None:
        self._scroller.scroll_end(animate=animate)

    def scroll_to(
        self, *, x: float | None = None, y: float | None = None, animate: bool = True
    ) -> None:
        self._scroller.scroll_to(x=x, y=y, animate=animate)

    def scroll_up(self, *, animate: bool = True) -> None:
        self._scroller.scroll_up(animate=animate)

    def scroll_down(self, *, animate: bool = True) -> None:
        self._scroller.scroll_down(animate=animate)

    def scroll_page_up(self, *, animate: bool = True) -> None:
        self._scroller.scroll_page_up(animate=animate)

    def scroll_page_down(self, *, animate: bool = True) -> None:
        self._scroller.scroll_page_down(animate=animate)

    def set_theme_and_lang(
        self,
        theme: Theme,
        lang: LanguageBundle,
        *,
        show_thinking: bool,
    ) -> None:
        self._app_theme = theme
        self._lang = lang
        self._show_thinking = show_thinking
        self._turn_cache.clear()
        self.invalidate_body()

    def invalidate_body(self) -> None:
        self._last_body_sig = None
        self._stream_prefix_sig = None
        self._stream_prompt_lines = []

    def _scroll_end_programmatic(self) -> None:
        self._programmatic_scroll = True
        try:
            self._scroller.scroll_end(animate=False, immediate=True)
        finally:
            self._programmatic_scroll = False

    def _scroll_to_programmatic(self, y: float) -> None:
        self._programmatic_scroll = True
        try:
            self._scroller.scroll_to(y=y, animate=False, immediate=True)
        finally:
            self._programmatic_scroll = False

    def clear_chat_caches(self, *, chat_id: str | None = None) -> None:
        """Drop all cached turn renderables and line buffers for the previous chat."""
        self._turn_cache.clear()
        self._last_turn_lines.clear()
        self._deferred_turn_indices.clear()
        self._last_turn_offsets.clear()
        self._stream_prompt_lines = []
        self._stream_prefix_sig = None
        self._cache_chat_id = chat_id
        self._follow_bottom = True

    def layout_metrics(self, *, multi_pane: bool) -> tuple[int, int, int, int]:
        """Return (pane_w, pane_h, col_width, left_pad) for current viewport dimensions."""
        pane_w = self.size.width
        pane_h = self.size.height
        if pane_w <= 0 or pane_h <= 0:
            if (
                self._target_size is not None
                and self._target_size[0] > 0
                and self._target_size[1] > 0
            ):
                pane_w, pane_h = self._target_size
            else:
                app_size = getattr(self.app, "size", None)
                if app_size is not None and app_size.width > 0 and app_size.height > 0:
                    pane_w = max(24, app_size.width)
                    pane_h = max(8, app_size.height - 4)
                else:
                    return 0, 0, 20, 0
        pane_w = max(24, pane_w)
        pane_h = max(8, pane_h)
        col_width = max(18, pane_w - 4) if multi_pane else max(20, pane_w - 6)
        left_pad = 1 if multi_pane else max(1, (pane_w - 2 - col_width) // 2)
        return pane_w, pane_h, col_width, left_pad

    def _on_scroller_y_changed(self, new_y: float) -> None:
        if not self._programmatic_scroll:
            max_y = self._scroller.max_scroll_y
            self._follow_bottom = max_y == 0 or new_y >= max(0, max_y - 3)
        sel_idx = self._last_state.selected_turn_index if self._last_state else None
        self._minimap.update_active_turn_for_scroll(new_y, selected_turn_index=sel_idx)
        if self._deferred_turn_indices and self._last_turn_offsets:
            anchor = max(0, bisect_right(self._last_turn_offsets, new_y + 1) - 1)
            if any(i in self._deferred_turn_indices for i in range(max(0, anchor - 2), anchor + 4)):
                cb = getattr(self.app, "schedule_visible_turns_upgrade", None)
                if callable(cb):
                    cb(self.pane_id, anchor)

    def scroll_to_adjacent_turn(
        self, delta: int, *, selected_turn_index: int | None = None
    ) -> bool:
        """Scroll viewport to the previous (`delta < 0`) or next (`delta > 0`) user turn."""
        offsets = self._last_turn_offsets
        if not offsets:
            return False
        cur_y = round(self._scroller.scroll_y)
        max_y = self._scroller.max_scroll_y
        if delta < 0:
            prev_offs = [off for off in offsets if off < cur_y]
            target_y = prev_offs[-1] if prev_offs else offsets[0]
        else:
            next_offs = [off for off in offsets if off > cur_y]
            target_y = min(max_y, next_offs[0]) if next_offs else max_y
        self._scroller.scroll_to(y=target_y, animate=False, immediate=True)
        self._minimap.update_active_turn_for_scroll(
            target_y, selected_turn_index=selected_turn_index
        )
        return True

    async def on_turn_minimap_turn_clicked(self, event: TurnMinimap.TurnClicked) -> None:
        offsets = self._minimap._turn_offsets
        if 0 <= event.turn_index < len(offsets):
            self.scroll_to(y=offsets[event.turn_index], animate=False)
            self._minimap._active_turn_idx = event.turn_index
            self._minimap.refresh()
        self.post_message(self.PaneClicked(self.pane_id))

    async def on_click(self, event: events.Click) -> None:
        del event
        if not self.screen.get_selected_text():
            self.post_message(self.PaneClicked(self.pane_id))

    def sync_view(
        self,
        state: PaneState,
        *,
        is_focused: bool,
        multi_pane: bool,
        pane_index: int = 1,
        has_accounts: bool,
        frame_idx: int = 0,
        spinner: str = "⠋",
        thinking_key: str = "alt+t",
    ) -> None:
        """Render current PaneState (start mascot, turns, or ephemeral card cleanly)."""
        self._last_state = state
        self._frame_idx = frame_idx
        theme = self._app_theme
        lang = self._lang

        header_sig = (
            multi_pane,
            is_focused,
            pane_index,
            self._has_top_border,
            theme.name,
            state.account_key,
            state.provider,
            state.chat_title,
            state.temporary,
            spinner if state.streaming else None,
        )
        if header_sig != self._header_sig:
            self._header_sig = header_sig
            if multi_pane:
                self.add_class("pane-bordered-focus" if is_focused else "pane-bordered")
                self.remove_class("pane-bordered" if is_focused else "pane-bordered-focus")
                if self._has_top_border:
                    self.add_class("pane-bordered-top-focus" if is_focused else "pane-bordered-top")
                    self.remove_class(
                        "pane-bordered-top" if is_focused else "pane-bordered-top-focus"
                    )
                else:
                    self.remove_class("pane-bordered-top")
                    self.remove_class("pane-bordered-top-focus")
                hdr = Text()
                hdr.append(
                    " ● " if is_focused else " ○ ",
                    style=rich_style(theme.accent if is_focused else theme.text_muted),
                )
                hdr.append(
                    f"#{pane_index} ",
                    style=rich_style(theme.accent_dim if is_focused else theme.text_muted),
                )
                if state.account_key and state.provider:
                    icon, p_rgb = PROVIDERS.get(state.provider, ("●", theme.accent))
                    hdr.append(f"{icon} ", style=rich_style(p_rgb))
                title = state.chat_title or "New Chat"
                hdr.append(
                    title,
                    style=rich_style(theme.text if is_focused else theme.text_dim, bold=is_focused),
                )
                if state.temporary:
                    hdr.append(" ◌", style=rich_style(theme.warn))
                if state.streaming:
                    hdr.append(f" {spinner}", style=rich_style(theme.accent_bright))
                self._header.display = True
                self._header.update(hdr)
            else:
                self.remove_class("pane-bordered")
                self.remove_class("pane-bordered-focus")
                self.remove_class("pane-bordered-top")
                self.remove_class("pane-bordered-top-focus")
                self._header.display = False

        pane_w, pane_h, col_width, left_pad = self.layout_metrics(multi_pane=multi_pane)
        if pane_w <= 0 or pane_h <= 0:
            self._body.set_lines([], width=1)
            self.invalidate_body()
            return

        snapshot = tuple(state.messages)
        if snapshot != self._message_snapshot:
            turns = state.turns()
            for idx in tuple(self._last_turn_lines):
                if idx >= len(turns) or idx >= len(self._turns) or self._turns[idx] != turns[idx]:
                    self._last_turn_lines.pop(idx)
            self._turns = turns
            self._message_snapshot = snapshot

        turns = self._turns
        card = state.ephemeral_card
        is_loading = (
            state.loading_source is not None and not turns and not state.streaming and card is None
        )
        is_welcome = not turns and not state.streaming and card is None and not is_loading
        anim_token = (
            (frame_idx, spinner)
            if (is_loading or is_welcome or (state.streaming and not state.live_text))
            else None
        )
        base_sig = (
            state.chat_id,
            state.account_key,
            state.provider,
            state.project_name,
            state.temporary,
            self._message_snapshot,
            state.loading_source,
            state.streaming,
            card,
            state.selected_turn_index,
            state.collapse_prompts,
            self._show_thinking,
            has_accounts,
            theme.name,
            id(lang),
            thinking_key,
            pane_w,
            pane_h,
            col_width,
            left_pad,
            self._defer_uncached_turns,
        )
        body_sig = (
            base_sig,
            state.live_text if state.streaming else "",
            state.live_thinking if state.streaming else "",
            anim_token,
        )
        if body_sig == self._last_body_sig:
            return
        if state.chat_id != self._cache_chat_id:
            self.clear_chat_caches(chat_id=state.chat_id)
        reuse_prefix = (
            state.streaming and card is None and bool(turns) and base_sig == self._stream_prefix_sig
        )
        self._last_body_sig = body_sig
        self._stream_prefix_sig = base_sig if state.streaming and card is None and turns else None
        if self._stream_prefix_sig is None:
            self._stream_prompt_lines = []

        # Loading indicator inside chat viewport when switching to a chat from DB or remote
        if is_loading:
            self._minimap.display = False
            msg_key = (
                "loading_from_db"
                if state.loading_source == "db"
                else "loading_branch"
                if state.loading_source == "branch"
                else "loading_from_remote"
            )
            load_line = Text()
            load_line.append(f"{spinner} ", style=rich_style(theme.accent_bright))
            load_line.append(lang.t(msg_key), style=rich_style(theme.text_dim, italic=True))
            pad_top = max(0, (pane_h - 3) // 2)
            pad_left = max(2, (pane_w - load_line.cell_len) // 2)
            rows = [Text("") for _ in range(pad_top)]
            centered = Text(" " * pad_left)
            centered.append_text(load_line)
            rows.append(centered)
            self._body.set_lines(rows, width=pane_w)
            return

        # Start screen with centered side-by-side mascot when no turns AND no temporary card active
        if is_welcome:
            self.clear_chat_caches(chat_id=state.chat_id)
            self._minimap.display = False
            self._body.set_lines(
                self._build_welcome_renderable(
                    state,
                    width=pane_w,
                    height=pane_h,
                    has_accounts=has_accounts,
                    frame_idx=frame_idx,
                ),
                width=pane_w,
            )
            return

        keep_prefix = 0
        start_turn = 0
        if reuse_prefix:
            start_turn = len(turns) - 1
            keep_prefix = self._last_turn_offsets[-1] - int(start_turn > 0)
            all_lines = self._body._lines[:keep_prefix]
            turn_offsets = self._last_turn_offsets[:-1]
            self._deferred_turn_indices.discard(start_turn)
        else:
            all_lines = [Text("")] if pane_h >= 6 and (turns or card is not None) else []
            turn_offsets = []
            self._deferred_turn_indices.clear()

        if len(self._turn_cache) > max(64, len(turns) * 2):
            self._turn_cache.clear()
        if state.chat_id != self._last_chat_id:
            self._last_turn_lines.clear()

        for idx in range(start_turn, len(turns)):
            u_msg, ai_msgs = turns[idx]
            if idx > 0:
                all_lines.append(Text(""))
            turn_offsets.append(len(all_lines))
            is_sel = state.selected_turn_index == idx
            streaming_here = state.streaming and idx == len(turns) - 1
            cache_key: tuple[object, ...] | None = None
            if not streaming_here:
                cache_key = build_turn_cache_key(
                    idx,
                    u_msg,
                    ai_msgs,
                    col_width=col_width,
                    left_pad=left_pad,
                    theme_name=theme.name,
                    provider=state.provider,
                    selected=is_sel,
                    collapse_prompts=state.collapse_prompts,
                    show_thinking=self._show_thinking,
                )
                cached = self._turn_cache.get(cache_key)
                if cached is not None:
                    cached_lines = cached[2]
                    self._last_turn_lines[idx] = cached_lines
                    all_lines.extend(cached_lines)
                    continue
                if self._defer_uncached_turns:
                    self._deferred_turn_indices.add(idx)
                    if idx in self._last_turn_lines:
                        all_lines.extend(self._last_turn_lines[idx])
                        continue
                    fallback_lines: list[Text] = []
                    if u_msg is not None and u_msg.text:
                        for ln in u_msg.text.splitlines()[:4]:
                            fallback_lines.append(Text(ln))
                    for a in ai_msgs:
                        if a.text:
                            for ln in a.text.splitlines()[:8]:
                                fallback_lines.append(Text(ln))
                    if fallback_lines:
                        all_lines.extend(indent_lines(fallback_lines, left_pad))
                        continue

            prompt_lines = self._stream_prompt_lines
            if streaming_here and not reuse_prefix:
                prompt_lines = indent_lines(
                    render_turn_prompt_lines(
                        idx,
                        u_msg,
                        col_width,
                        theme,
                        selected=is_sel,
                        collapse_prompts=state.collapse_prompts,
                        followed_by_reply=True,
                    ),
                    left_pad,
                )
                if self._stream_prefix_sig is not None:
                    self._stream_prompt_lines = prompt_lines

            turn_lines = render_turn_pair_lines(
                idx,
                u_msg,
                ai_msgs,
                col_width,
                theme,
                include_prompt=not streaming_here,
                provider=state.provider,
                selected=is_sel,
                collapse_prompts=state.collapse_prompts,
                show_thinking=self._show_thinking,
                is_streaming=streaming_here,
                live_text=state.live_text if streaming_here else "",
                live_thinking=state.live_thinking if streaming_here else "",
                spinner=spinner,
                thinking_label=lang.t("thinking"),
                expand_hint=lang.t("thinking_expand", shortcut=thinking_key),
                collapse_hint=lang.t("thinking_collapse", shortcut=thinking_key),
            )
            indented = indent_lines(turn_lines, left_pad)
            if streaming_here:
                indented[:0] = prompt_lines
                if reuse_prefix:
                    keep_prefix += int(idx > 0) + len(prompt_lines)
            self._last_turn_lines[idx] = indented
            if cache_key is not None:
                self._turn_cache[cache_key] = (u_msg, ai_msgs, indented)
            all_lines.extend(indented)

        if card is not None:
            if turns:
                all_lines.append(Text(""))
            card_lines = render_ephemeral_card_lines(
                card.title,
                card.body,
                col_width,
                theme,
                kind=card.kind,
                language=card.language,
                hint=lang.t("ephemeral_hint"),
            )
            all_lines.extend(indent_lines(card_lines, left_pad))

        restored = self._restored_scroll
        self._restored_scroll = None
        chat_switched = state.chat_id != self._last_chat_id or (
            self._last_msg_count == 0 and len(state.messages) > 0
        )
        if chat_switched:
            self._follow_bottom = True
        if restored is not None:
            was_at_bottom, old_scroll_y, prev_max_scroll = restored
            self._follow_bottom = was_at_bottom
        else:
            prev_max_scroll = self._scroller.max_scroll_y
            old_scroll_y = self._scroller.scroll_y
            was_at_bottom = (
                self._follow_bottom
                or prev_max_scroll == 0
                or old_scroll_y >= max(0, prev_max_scroll - 3)
            )
        self._last_chat_id = state.chat_id
        self._last_msg_count = len(state.messages)

        self._minimap.configure(
            turn_offsets,
            viewport_h=pane_h,
            active_turn_idx=state.selected_turn_index,
            theme=theme,
        )
        body_w = max(1, pane_w - (2 if self._minimap.display else 0))

        old_turn_offsets = self._last_turn_offsets
        self._last_turn_offsets = list(turn_offsets)
        prev_selected_idx = self._last_selected_turn_index
        self._last_selected_turn_index = state.selected_turn_index

        def _scroll_turn_anchored() -> None:
            if (
                old_turn_offsets
                and len(old_turn_offsets) == len(turn_offsets)
                and len(turn_offsets) > 0
            ):
                anchor_idx = max(0, bisect_right(old_turn_offsets, old_scroll_y + 1) - 1)
                delta_in_turn = old_scroll_y - old_turn_offsets[anchor_idx]
                new_max = max(0, len(all_lines) - pane_h)
                target_y = max(0, min(new_max, turn_offsets[anchor_idx] + delta_in_turn))
            else:
                ratio = old_scroll_y / prev_max_scroll
                new_max = max(0, len(all_lines) - pane_h)
                target_y = round(ratio * new_max)
            if target_y != old_scroll_y:
                self._scroll_to_programmatic(target_y)
                self.call_after_refresh(self._scroll_to_programmatic, target_y)
            self._minimap.update_active_turn_for_scroll(
                target_y, selected_turn_index=state.selected_turn_index
            )

        def _apply_lines_and_scroll() -> None:
            self._body.set_lines(all_lines, width=body_w, keep_prefix=keep_prefix)
            new_virtual_h = max(1, len(all_lines))
            height_changed = self._scroller.virtual_size.height != new_virtual_h
            if height_changed:
                self._scroller.virtual_size = Size(self._scroller.virtual_size.width, new_virtual_h)

            # Scroll to top for cards; follow selected turn on selection change; else preserve anchor
            if card is not None and not turns:
                self._scroller.scroll_home(animate=False, immediate=True)
                self.call_after_refresh(self._scroller.scroll_home, animate=False, immediate=True)
            elif state.selected_turn_index is not None and 0 <= state.selected_turn_index < len(
                turn_offsets
            ):
                if state.selected_turn_index != prev_selected_idx:
                    new_max = max(0, len(all_lines) - pane_h)
                    target_y = max(0, min(new_max, turn_offsets[state.selected_turn_index]))
                    self._scroller.scroll_to(y=target_y, animate=False, immediate=True)
                    self.call_after_refresh(
                        self._scroller.scroll_to, y=target_y, animate=False, immediate=True
                    )
                    self._minimap.update_active_turn_for_scroll(
                        target_y, selected_turn_index=state.selected_turn_index
                    )
                elif prev_max_scroll > 0:
                    _scroll_turn_anchored()
            elif state.selected_turn_index is None:
                if chat_switched or (
                    was_at_bottom
                    and (
                        height_changed
                        or restored is not None
                        or self._scroller.scroll_y < self._scroller.max_scroll_y
                    )
                ):
                    self._scroll_end_programmatic()
                    self.call_after_refresh(self._scroll_end_programmatic)
                elif not was_at_bottom and prev_max_scroll > 0:
                    _scroll_turn_anchored()

        if self.is_attached:
            with self.app.batch_update():
                _apply_lines_and_scroll()
        else:
            _apply_lines_and_scroll()
        if chat_switched or was_at_bottom:
            self._minimap.update_active_turn_for_scroll(
                max(0, len(all_lines) - pane_h), selected_turn_index=state.selected_turn_index
            )

    def _build_welcome_renderable(
        self,
        state: PaneState,
        *,
        width: int,
        height: int,
        has_accounts: bool,
        frame_idx: int,
    ) -> list[Text]:
        theme = self._app_theme
        lang = self._lang

        title_line = Text()
        title_line.append("SiopeChat", style=rich_style(theme.accent_bright, bold=True))
        title_line.append("  v2.0", style=rich_style(theme.text_muted))

        # Keep Zero Duplication Rule intact: do not repeat model/effort from bottom bar
        meta_lines: list[Text] = []
        if not has_accounts:
            for ln in textwrap.wrap(lang.t("no_accounts_hint"), width=38):
                meta_lines.append(Text(ln, style=rich_style(theme.warn)))
        else:
            if state.account_key:
                short_acc = (
                    state.account_key.split(":", 1)[-1]
                    if ":" in state.account_key
                    else state.account_key
                )
                acc_line = Text()
                icon, p_rgb = PROVIDERS.get(state.provider, ("●", theme.accent))
                acc_line.append(f"{icon} ", style=rich_style(p_rgb))
                acc_line.append(short_acc, style=rich_style(theme.text_dim))
                meta_lines.append(acc_line)
            if state.project_name:
                meta_lines.append(Text(f"◇ {state.project_name}", style=rich_style(theme.text_dim)))
            if state.temporary:
                meta_lines.append(Text("◌ Temp Chat", style=rich_style(theme.warn)))

        def _hint_row(cmds: tuple[str, ...]) -> Text:
            row = Text()
            for idx, c in enumerate(cmds):
                if idx > 0:
                    row.append("  ")
                row.append("/", style=rich_style(theme.accent_dim))
                row.append(c, style=rich_style(theme.text_muted))
            return row

        hint_1 = _hint_row(("model", "chat-list", "project", "split"))
        hint_2 = _hint_row(("theme", "sync", "account", "help"))

        info_lines: list[Text] = [title_line, Text("")]
        if meta_lines:
            info_lines.extend(meta_lines)
            info_lines.append(Text(""))
        info_lines.extend([hint_1, hint_2])
        info_w = max((ln.cell_len for ln in info_lines), default=20)

        # Match tui_preview responsive step-down (hero -> compact -> mini badge)
        mascot_size = self._mascot.size_for(width, height)
        if mascot_size == "hero":
            mw, mh = self._mascot.dimensions("hero")
            if mw + 3 + info_w > width - 2 or mh > height:
                mascot_size = self._mascot.size_for(min(width, 76), min(height, 20))
        if mascot_size is not None:
            mw, mh = self._mascot.dimensions(mascot_size)
            if mw + 3 + info_w > width - 2 or mh > height:
                mascot_size = None

        content_lines: list[Text] = []
        if mascot_size is not None:
            m_lines = self._mascot.render_rich(frame_idx, theme.mascot, size=mascot_size)
            mw, mh = self._mascot.dimensions(mascot_size)
            block_h = max(mh, len(info_lines))
            m_top = (block_h - mh) // 2
            i_top = (block_h - len(info_lines)) // 2
            gap = 3
            total_w = mw + gap + info_w
            left_pad = max(1, (width - total_w) // 2)

            for r in range(block_h):
                m_idx = r - m_top
                i_idx = r - i_top
                row = Text(" " * left_pad)
                if 0 <= m_idx < mh:
                    ml = m_lines[m_idx]
                    row.append_text(ml)
                    rem = max(0, mw - ml.cell_len)
                    if rem:
                        row.append(" " * rem)
                else:
                    row.append(" " * mw)
                row.append(" " * gap)
                if 0 <= i_idx < len(info_lines):
                    row.append_text(info_lines[i_idx])
                content_lines.append(row)
        else:
            compact_title = Text()
            compact_title.append_text(self._mascot.mini_badge(frame_idx, theme.mascot))
            compact_title.append("  ")
            compact_title.append_text(title_line)
            compact_lines = [compact_title, Text(""), *meta_lines]
            if meta_lines:
                compact_lines.append(Text(""))
            compact_lines.extend([hint_1, hint_2])
            block_w = min(
                max(10, width - 2), max((ln.cell_len for ln in compact_lines), default=10)
            )
            left_pad = max(1, (width - block_w) // 2)
            for ln in compact_lines:
                row = Text(" " * left_pad)
                row.append_text(ln)
                content_lines.append(row)

        top_pad = max(0, (height - len(content_lines)) // 2)
        final_lines = [Text("") for _ in range(top_pad)] + content_lines
        return final_lines
