"""Individual split chat pane widget with mascot welcome, turns, selection, and ephemeral cards."""

from __future__ import annotations

from bisect import bisect_left, bisect_right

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
    render_assistant_turn_lines,
    render_ephemeral_card_lines,
    render_turn_pair_lines,
    render_turn_prompt_lines,
)
from ..markdown.inline import _wrap_plain
from ..mascot import MascotRenderer
from ..state import EphemeralCard, PaneState
from ..theme import Theme, rich_style
from .chat_renderer import (
    TurnCache,
    build_loading_lines,
    build_pane_header_text,
    build_turn_cache_key,
    build_welcome_lines,
    precompute_turns_for_pane,
)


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
        self._cached_width: int = 0
        self._strip_cache: dict[tuple[int, int], Strip] = {}
        self._base_style: Style | None = None
        self._plain_cache: str | None = None

    def notify_style_update(self) -> None:
        super().notify_style_update()
        self._base_style = None
        self._cached_width = self.size.width
        self._strip_cache.clear()

    def _size_updated(
        self, size: Size, virtual_size: Size, container_size: Size, layout: bool = True
    ) -> bool:
        changed = super()._size_updated(size, virtual_size, container_size, layout=layout)
        self._cached_width = self.size.width
        return changed

    def set_lines(self, lines: list[Text], *, width: int = 1, keep_prefix: int = 0) -> None:
        old_lines = self._lines
        old_len = len(old_lines)
        old_w = self._content_width
        new_w = max(1, width)
        self._lines = lines
        self._content_width = new_w
        if keep_prefix and new_w == old_w:
            limit = min(old_len, len(lines))
            while (
                keep_prefix < limit
                and old_lines[keep_prefix].plain == lines[keep_prefix].plain
                and old_lines[keep_prefix]._spans == lines[keep_prefix]._spans
                and old_lines[keep_prefix].style == lines[keep_prefix].style
            ):
                keep_prefix += 1
            if self._strip_cache:
                stale_keys = [key for key in self._strip_cache if key[0] >= keep_prefix]
                if len(stale_keys) == len(self._strip_cache):
                    self._strip_cache.clear()
                else:
                    for key in stale_keys:
                        del self._strip_cache[key]
        else:
            self._strip_cache.clear()
        self._plain_cache = None
        need_layout = len(lines) != old_len or new_w != old_w
        self.refresh(layout=need_layout)

    def get_content_width(self, container: Size, viewport: Size) -> int:
        del container, viewport
        return self._content_width

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        del container, viewport, width
        return max(1, len(self._lines))

    def _get_base_style(self) -> Style:
        base_style = self._base_style
        if base_style is None:
            base_style = self.rich_style
            self._base_style = base_style
        return base_style

    def render_line(self, y: int) -> Strip:
        width = self._cached_width or self._content_width
        if y < 0 or y >= len(self._lines):
            return Strip.blank(width, self._get_base_style())

        cache_key = (y, width)
        strip = self._strip_cache.get(cache_key)
        if strip is None:
            if len(self._strip_cache) >= 512:
                self._strip_cache.pop(next(iter(self._strip_cache)))
            base_style = self._get_base_style()
            line = self._lines[y]
            plain = line.plain
            if not plain:
                strip = Strip.blank(width, base_style).apply_offsets(0, y)
            elif "\n" not in plain and line.cell_len <= width:
                if not line._spans and not line.style:
                    segs = [Segment(plain, base_style)]
                else:
                    segs = list(
                        Segment.apply_style(line.render(self.app.console, end=""), base_style)
                    )
                strip = Strip(segs).adjust_cell_length(width, base_style).apply_offsets(0, y)
            else:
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
        self._strip_base_style: Style | None = None
        self._blank_strip: Strip | None = None
        self._dim_strip: Strip | None = None
        self._active_strip: Strip | None = None
        self._cached_height: int = 0
        self._cached_geom: tuple[int, int] | None = None

    def _recompute_geom(self) -> tuple[int, int] | None:
        count = len(self._turn_offsets)
        h = self._cached_height if self._cached_height > 0 else self._viewport_h
        if count <= 0 or h <= 2 or count > h - 2:
            self._cached_geom = None
        else:
            self._cached_geom = ((h - count) // 2, count)
        return self._cached_geom

    def notify_style_update(self) -> None:
        super().notify_style_update()
        self._strip_base_style = None
        self._cached_height = self.size.height
        self._recompute_geom()

    def _size_updated(
        self, size: Size, virtual_size: Size, container_size: Size, layout: bool = True
    ) -> bool:
        changed = super()._size_updated(size, virtual_size, container_size, layout=layout)
        self._cached_height = self.size.height
        self._recompute_geom()
        return changed

    def _ensure_strips(self) -> tuple[Strip, Strip, Strip]:
        if self._strip_base_style is None:
            base_style = self.rich_style
            self._strip_base_style = base_style
            self._blank_strip = Strip.blank(2, base_style)
            self._dim_strip = Strip([Segment(" ", base_style), Segment("▮", self._dim_style)])
            self._active_strip = Strip([Segment(" ", base_style), Segment("▮", self._active_style)])
        return self._blank_strip, self._dim_strip, self._active_strip  # type: ignore[return-value]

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
        self._turn_offsets = list(turn_offsets)
        self._viewport_h = viewport_h
        self._selected_turn_idx = active_turn_idx
        if theme is not self._theme:
            self._theme = theme
            self._active_style = rich_style(theme.accent_bright, bold=True)
            self._dim_style = rich_style(theme.accent_dim)
            self._strip_base_style = None
        if active_turn_idx is not None:
            self._active_turn_idx = active_turn_idx
        elif not self._turn_offsets:
            self._active_turn_idx = None
        elif self._active_turn_idx is not None and self._active_turn_idx >= len(self._turn_offsets):
            self._active_turn_idx = len(self._turn_offsets) - 1
        self.display = self._recompute_geom() is not None
        self.refresh()

    def minimap_geometry(self) -> tuple[int, int] | None:
        """Return (start_row, count) when ticks fit vertically in viewport, else None."""
        return self._recompute_geom()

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
        blank_strip, dim_strip, active_strip = self._ensure_strips()
        geom = self._cached_geom
        if geom is not None:
            start_row, count = geom
            if start_row <= y < start_row + count:
                return active_strip if (y - start_row) == self._active_turn_idx else dim_strip
        return blank_strip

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


__all__ = [
    "ChatBodyView",
    "ChatPaneView",
    "TurnCache",
    "TurnMinimap",
    "build_turn_cache_key",
    "precompute_turns_for_pane",
]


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
        self._last_state: PaneState | None = None
        self._last_body_sig: tuple[object, ...] | None = None
        self._stream_prefix_sig: tuple[object, ...] | None = None
        self._stream_prompt_lines: list[Text] = []
        self._header_sig: tuple[object, ...] | None = None
        self._message_snapshot: list[MessageRecord] = []
        self._messages_version: int = 0
        self._turns: list[tuple[MessageRecord | None, list[MessageRecord]]] = []
        self._last_chat_id: str | None = None
        self._cache_chat_id: str | None = None
        self._last_msg_count: int = 0
        self._last_turn_offsets: list[int] = []
        self._last_selected_turn_index: int | None = None
        self._last_card: EphemeralCard | None = None
        self._target_size: tuple[int, int] | None = None
        self._has_left_border: bool = False
        self._has_top_border: bool = False
        self._restored_scroll: tuple[bool, float, float] | None = None
        self._follow_bottom: bool = True
        self._programmatic_scroll: bool = False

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
        self._last_turn_offsets.clear()
        self._stream_prompt_lines = []
        self._stream_prefix_sig = None
        self._defer_uncached_turns = False
        self._cache_chat_id = chat_id
        self._last_card = None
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
            self._follow_bottom = max_y == 0 or new_y >= max_y
        sel_idx = self._last_state.selected_turn_index if self._last_state else None
        self._minimap.update_active_turn_for_scroll(new_y, selected_turn_index=sel_idx)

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
            pos = bisect_left(offsets, cur_y) - 1
            target_y = offsets[pos] if pos >= 0 else offsets[0]
        else:
            pos = bisect_right(offsets, cur_y)
            target_y = min(max_y, offsets[pos]) if pos < len(offsets) else max_y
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
        pane_index: int = 0,
        swap_role: str | None = None,
        has_accounts: bool,
        frame_idx: int = 0,
        spinner: str = "⠋",
        thinking_key: str = "ctrl+x r",
        prompt_collapse_key: str = "ctrl+r",
        available_update_version: str | None = None,
        backend_version: str | None = None,
        backend_update_version: str | None = None,
    ) -> None:
        """Render current PaneState (start mascot, turns, or ephemeral card cleanly)."""
        self._last_state = state
        theme = self._app_theme
        lang = self._lang

        show_single_header = bool(
            not multi_pane
            and (
                state.chat_id
                or state.messages
                or state.temporary
                or (state.chat_title and state.chat_title != "New Chat")
            )
        )
        header_sig = (
            multi_pane,
            show_single_header,
            is_focused,
            pane_index,
            swap_role,
            self._has_left_border,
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
                if self._has_left_border:
                    self.add_class("pane-bordered-focus" if is_focused else "pane-bordered")
                    self.remove_class("pane-bordered" if is_focused else "pane-bordered-focus")
                else:
                    self.remove_class("pane-bordered")
                    self.remove_class("pane-bordered-focus")
                if self._has_top_border:
                    self.add_class("pane-bordered-top-focus" if is_focused else "pane-bordered-top")
                    self.remove_class(
                        "pane-bordered-top" if is_focused else "pane-bordered-top-focus"
                    )
                else:
                    self.remove_class("pane-bordered-top")
                    self.remove_class("pane-bordered-top-focus")
                self.remove_class("pane-swap-source", "pane-swap-target")
                if swap_role == "source":
                    self.add_class("pane-swap-source")
                elif swap_role == "target":
                    self.add_class("pane-swap-target")
                self._header.display = True
                self._header.update(
                    build_pane_header_text(
                        state,
                        theme,
                        is_focused=is_focused,
                        pane_index=pane_index,
                        spinner=spinner,
                        multi_pane=True,
                        swap_role=swap_role,
                    )
                )
            else:
                self.remove_class("pane-bordered")
                self.remove_class("pane-bordered-focus")
                self.remove_class("pane-bordered-top")
                self.remove_class("pane-bordered-top-focus")
                if show_single_header:
                    self._header.display = True
                    self._header.update(
                        build_pane_header_text(
                            state,
                            theme,
                            is_focused=True,
                            pane_index=pane_index,
                            spinner=spinner,
                            multi_pane=False,
                        )
                    )
                else:
                    self._header.display = False

        pane_w, pane_h, col_width, left_pad = self.layout_metrics(multi_pane=multi_pane)
        if pane_w <= 0 or pane_h <= 0:
            self._body.set_lines([], width=1)
            self.invalidate_body()
            return

        if state.messages != self._message_snapshot:
            turns = state.turns()
            for idx in tuple(self._last_turn_lines):
                if idx >= len(turns) or idx >= len(self._turns) or self._turns[idx] != turns[idx]:
                    self._last_turn_lines.pop(idx)
            self._turns = turns
            self._message_snapshot = list(state.messages)
            self._messages_version += 1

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
            self._messages_version,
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
            prompt_collapse_key,
            available_update_version,
            backend_version,
            backend_update_version,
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
            state.streaming
            and card is None
            and bool(turns)
            and len(self._last_turn_offsets) == len(turns)
            and base_sig == self._stream_prefix_sig
        )
        self._last_body_sig = body_sig
        self._stream_prefix_sig = base_sig if state.streaming and card is None and turns else None
        if self._stream_prefix_sig is None:
            self._stream_prompt_lines = []

        # Loading indicator inside chat viewport when switching to a chat from DB or remote
        if is_loading:
            self._minimap.display = False
            self._body.set_lines(
                build_loading_lines(
                    state.loading_source,
                    pane_w=pane_w,
                    pane_h=pane_h,
                    spinner=spinner,
                    theme=theme,
                    lang=lang,
                ),
                width=pane_w,
            )
            return

        # Start screen with centered side-by-side mascot when no turns AND no temporary card active
        if is_welcome:
            if self._turn_cache or self._last_turn_lines or self._cache_chat_id != state.chat_id:
                self.clear_chat_caches(chat_id=state.chat_id)
            self._minimap.display = False
            self._body.set_lines(
                build_welcome_lines(
                    state,
                    theme=theme,
                    lang=lang,
                    mascot=self._mascot,
                    width=pane_w,
                    height=pane_h,
                    has_accounts=has_accounts,
                    frame_idx=frame_idx,
                    available_update_version=available_update_version,
                    backend_version=backend_version,
                    backend_update_version=backend_update_version,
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
        else:
            all_lines = [Text("")] if pane_h >= 6 and (turns or card is not None) else []
            turn_offsets = []

        max_turn_cache = max(64, len(turns) * 2)
        while len(self._turn_cache) > max_turn_cache:
            self._turn_cache.pop(next(iter(self._turn_cache)))
        if state.chat_id != self._last_chat_id:
            self._last_turn_lines.clear()

        if state.streaming and not turns:
            stream_lines = render_assistant_turn_lines(
                None,
                col_width,
                theme,
                provider=state.provider,
                show_thinking=self._show_thinking,
                is_streaming=True,
                live_text=state.live_text,
                live_thinking=state.live_thinking,
                spinner=spinner,
                thinking_label=lang.t("thinking"),
                expand_hint=lang.t("thinking_expand", shortcut=thinking_key),
                collapse_hint=lang.t("thinking_collapse", shortcut=thinking_key),
            )
            all_lines.extend(indent_lines(stream_lines, left_pad))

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
                    thinking_key=thinking_key,
                    prompt_collapse_key=prompt_collapse_key,
                )
                cached = self._turn_cache.get(cache_key)
                if cached is not None:
                    cached_lines = cached[2]
                    self._last_turn_lines[idx] = cached_lines
                    all_lines.extend(cached_lines)
                    continue
                if self._defer_uncached_turns:
                    if idx in self._last_turn_lines:
                        all_lines.extend(self._last_turn_lines[idx])
                        continue
                    fallback_lines: list[Text] = []
                    if u_msg is not None:
                        fallback_lines.extend(
                            render_turn_prompt_lines(
                                idx,
                                u_msg,
                                col_width,
                                theme,
                                selected=is_sel,
                                collapse_prompts=state.collapse_prompts,
                                followed_by_reply=bool(ai_msgs),
                                prompt_expand_hint=lang.t(
                                    "prompt_expand", shortcut=prompt_collapse_key
                                ),
                                prompt_collapse_hint=lang.t(
                                    "prompt_collapse", shortcut=prompt_collapse_key
                                ),
                            )
                        )
                    for a in ai_msgs:
                        if a.text:
                            for ln in a.text.splitlines()[:8]:
                                for wrapped in _wrap_plain(ln, col_width):
                                    fallback_lines.append(Text(wrapped))
                    if fallback_lines:
                        padded = indent_lines(fallback_lines, left_pad)
                        self._last_turn_lines[idx] = padded
                        all_lines.extend(padded)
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
                        prompt_expand_hint=lang.t("prompt_expand", shortcut=prompt_collapse_key),
                        prompt_collapse_hint=lang.t(
                            "prompt_collapse", shortcut=prompt_collapse_key
                        ),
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
                prompt_expand_hint=lang.t("prompt_expand", shortcut=prompt_collapse_key),
                prompt_collapse_hint=lang.t("prompt_collapse", shortcut=prompt_collapse_key),
            )
            indented = indent_lines(turn_lines, left_pad)
            if streaming_here:
                indented[:0] = prompt_lines
                if reuse_prefix:
                    keep_prefix += int(idx > 0) + len(prompt_lines)
            self._last_turn_lines[idx] = indented
            if cache_key is not None:
                self._turn_cache[cache_key] = (u_msg, ai_msgs, indented)
                if len(self._turn_cache) > max_turn_cache:
                    self._turn_cache.pop(next(iter(self._turn_cache)))
            all_lines.extend(indented)

        card_start_y = len(all_lines)
        card_opened = card is not None and card is not self._last_card
        self._last_card = card
        if card is not None:
            if turns:
                all_lines.append(Text(""))
                card_start_y = len(all_lines)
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
            old_line_count = len(self._body._lines)
            self._body.set_lines(all_lines, width=body_w, keep_prefix=keep_prefix)
            height_changed = len(all_lines) != old_line_count

            # Scroll to top for cards; follow selected turn on selection change; else preserve anchor
            if card is not None and not turns:
                self._scroller.scroll_home(animate=False, immediate=True)
                self.call_after_refresh(self._scroller.scroll_home, animate=False, immediate=True)
            elif card_opened and turns:
                self._scroll_to_programmatic(card_start_y)
                self.call_after_refresh(self._scroll_to_programmatic, card_start_y)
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
                if chat_switched or (was_at_bottom and (height_changed or restored is not None)):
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
