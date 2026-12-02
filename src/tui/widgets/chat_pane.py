"""Individual split chat pane widget with mascot welcome, turns, selection, and ephemeral cards."""

from __future__ import annotations

import textwrap

from rich.text import Text
from textual import events
from textual.containers import VerticalScroll
from textual.message import Message
from textual.widgets import Static

from ..lang import LanguageBundle
from ..markdown import indent_lines, render_ephemeral_card_lines, render_turn_pair_lines
from ..mascot import MascotRenderer
from ..state import PaneState
from ..theme import PROVIDERS, Theme, rich_style


class ChatPaneView(VerticalScroll):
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
        VerticalScroll.__init__(self, id=f"pane-{pane_id}")
        self.pane_id = pane_id
        self._app_theme = theme
        self._lang = lang
        self._mascot = mascot
        self._show_thinking = show_thinking
        self._header = Static("", classes="pane-mini-hdr")
        self._body = Static("", classes="pane-body")
        self._turn_cache: dict[tuple[object, ...], list[Text]] = {}
        self._last_state: PaneState | None = None
        self._frame_idx = 0

    def compose(self):
        yield self._header
        yield self._body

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
    ) -> None:
        """Render current PaneState (start mascot, turns, or ephemeral card cleanly)."""
        self._last_state = state
        self._frame_idx = frame_idx
        theme = self._app_theme
        lang = self._lang

        # Light pane header only when split (>1 pane) so single-pane stays zero-chrome & zero-duplication
        if multi_pane:
            self.add_class("pane-bordered-focus" if is_focused else "pane-bordered")
            self.remove_class("pane-bordered" if is_focused else "pane-bordered-focus")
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
            self._header.display = False

        pane_w = self.size.width
        pane_h = self.size.height
        if pane_w <= 0 or pane_h <= 0:
            app_size = getattr(self.app, "size", None)
            if app_size is not None and app_size.width > 0 and app_size.height > 0:
                pane_w = max(24, app_size.width)
                pane_h = max(8, app_size.height - 4)
            else:
                self._body.update("")
                return
        pane_w = max(24, pane_w)
        pane_h = max(8, pane_h)
        col_width = max(18, pane_w - 2) if multi_pane else max(20, min(96, pane_w - 4))
        left_pad = 1 if multi_pane else max(0, (pane_w - col_width) // 2)

        turns = state.turns()
        all_lines: list[Text] = []

        # Loading indicator inside chat viewport when switching to a chat from DB or remote
        if (
            state.loading_source is not None
            and not turns
            and not state.streaming
            and state.ephemeral_card is None
        ):
            msg_key = "loading_from_db" if state.loading_source == "db" else "loading_from_remote"
            load_line = Text()
            load_line.append(f"{spinner} ", style=rich_style(theme.accent_bright))
            load_line.append(lang.t(msg_key), style=rich_style(theme.text_dim, italic=True))
            pad_top = max(0, (pane_h - 3) // 2)
            pad_left = max(2, (pane_w - load_line.cell_len) // 2)
            rows = [Text("") for _ in range(pad_top)]
            centered = Text(" " * pad_left)
            centered.append_text(load_line)
            rows.append(centered)
            self._body.update(Text("\n").join(rows))
            return

        # Start screen with centered side-by-side mascot when no turns AND no temporary card active
        if not turns and not state.streaming and state.ephemeral_card is None:
            self._body.update(
                self._build_welcome_renderable(
                    state,
                    width=pane_w,
                    height=pane_h,
                    has_accounts=has_accounts,
                    frame_idx=frame_idx,
                )
            )
            return

        if pane_h >= 6 and (turns or state.ephemeral_card is not None):
            all_lines.append(Text(""))

        if len(self._turn_cache) > max(64, len(turns) * 2):
            self._turn_cache.clear()

        for idx, (u_msg, ai_msgs) in enumerate(turns):
            if idx > 0:
                all_lines.append(Text(""))
            is_sel = state.selected_turn_index == idx
            streaming_here = state.streaming and idx == len(turns) - 1
            cache_key: tuple[object, ...] | None = None
            if not streaming_here:
                cache_key = (
                    idx,
                    u_msg.id if u_msg is not None else None,
                    len(u_msg.text) if u_msg is not None else 0,
                    tuple(
                        (
                            a.id,
                            len(a.text),
                            len(a.parts),
                            len(a.sources),
                            len(a.artifacts),
                            a.metrics.tokens_per_second if a.metrics else None,
                            len(a.metrics.spark) if a.metrics else 0,
                        )
                        for a in ai_msgs
                    ),
                    col_width,
                    left_pad,
                    theme.name,
                    state.provider,
                    is_sel,
                    state.collapse_prompts,
                    self._show_thinking,
                )
                cached_lines = self._turn_cache.get(cache_key)
                if cached_lines is not None:
                    all_lines.extend(cached_lines)
                    continue

            turn_lines = render_turn_pair_lines(
                idx,
                u_msg,
                ai_msgs,
                col_width,
                theme,
                provider=state.provider,
                selected=is_sel,
                collapse_prompts=state.collapse_prompts,
                show_thinking=self._show_thinking,
                is_streaming=streaming_here,
                live_text=state.live_text if streaming_here else "",
                live_thinking=state.live_thinking if streaming_here else "",
                spinner=spinner,
                thinking_label=lang.t("thinking"),
                expand_hint=lang.t("thinking_expand"),
                collapse_hint=lang.t("thinking_collapse"),
            )
            indented = indent_lines(turn_lines, left_pad)
            if cache_key is not None:
                self._turn_cache[cache_key] = indented
            all_lines.extend(indented)

        if state.ephemeral_card is not None:
            if turns:
                all_lines.append(Text(""))
            card = state.ephemeral_card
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

        self._body.update(Text("\n").join(all_lines))

        # Scroll to top when viewing an ephemeral card (like /help); anchor selection; else follow bottom
        if state.ephemeral_card is not None and not turns:
            self.scroll_home(animate=False)
        elif state.selected_turn_index is None:
            self.scroll_end(animate=False)

    def _build_welcome_renderable(
        self,
        state: PaneState,
        *,
        width: int,
        height: int,
        has_accounts: bool,
        frame_idx: int,
    ) -> Text:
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
        return Text("\n").join(final_lines)
