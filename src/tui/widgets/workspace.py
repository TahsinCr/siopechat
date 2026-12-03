"""Recursive 2D split-pane workspace container builder."""

from __future__ import annotations

from textual.containers import Container, Horizontal, Vertical

from ..lang import LanguageBundle
from ..mascot import MascotRenderer
from ..state import SplitNode, WorkspaceManager
from ..theme import Theme
from .chat_pane import ChatPaneView


class WorkspaceGrid(Container):
    """Renders arbitrary nested horizontal/vertical splits up to MAX_PANES=9."""

    def __init__(self) -> None:
        Container.__init__(self, id="workspace")
        self.pane_views: dict[str, ChatPaneView] = {}

    async def rebuild(
        self,
        workspace: WorkspaceManager,
        *,
        theme: Theme,
        lang: LanguageBundle,
        mascot: MascotRenderer,
        show_thinking: bool,
        pane_rects: dict[str, tuple[int, int, int, int]] | None = None,
    ) -> None:
        """Rebuild widget hierarchy when splits change cleanly without losing view caches or scroll."""
        snapshots: dict[str, dict[str, object]] = {}
        for pid, old_view in self.pane_views.items():
            prev_max = old_view._scroller.max_scroll_y
            old_y = old_view._scroller.scroll_y
            was_bot = prev_max == 0 or old_y >= max(0, prev_max - 3)
            snapshots[pid] = {
                "turn_cache": old_view._turn_cache,
                "last_turn_lines": old_view._last_turn_lines,
                "defer_uncached_turns": old_view._defer_uncached_turns,
                "last_chat_id": old_view._last_chat_id,
                "last_msg_count": old_view._last_msg_count,
                "last_turn_offsets": list(old_view._last_turn_offsets),
                "last_selected_turn_index": old_view._last_selected_turn_index,
                "restored_scroll": (was_bot, old_y, prev_max),
            }
        await self.remove_children()
        self.pane_views.clear()
        root_widget = self._build_node(
            workspace.root,
            theme=theme,
            lang=lang,
            mascot=mascot,
            show_thinking=show_thinking,
            pane_rects=pane_rects or {},
            snapshots=snapshots,
        )
        await self.mount(root_widget)

    def _build_node(
        self,
        node: SplitNode,
        *,
        theme: Theme,
        lang: LanguageBundle,
        mascot: MascotRenderer,
        show_thinking: bool,
        pane_rects: dict[str, tuple[int, int, int, int]],
        snapshots: dict[str, dict[str, object]],
    ):
        if node.kind == "leaf":
            pid = node.pane_id or "pane_1"
            view = ChatPaneView(
                pid,
                theme=theme,
                lang=lang,
                mascot=mascot,
                show_thinking=show_thinking,
            )
            rect = pane_rects.get(pid)
            if rect is not None:
                view._target_size = (rect[2], rect[3])
            snap = snapshots.get(pid)
            if snap is not None:
                view._turn_cache = snap["turn_cache"]  # type: ignore[assignment]
                view._last_turn_lines = snap["last_turn_lines"]  # type: ignore[assignment]
                view._defer_uncached_turns = bool(snap["defer_uncached_turns"])
                view._last_chat_id = snap["last_chat_id"]  # type: ignore[assignment]
                view._last_msg_count = snap["last_msg_count"]  # type: ignore[assignment]
                view._last_turn_offsets = snap["last_turn_offsets"]  # type: ignore[assignment]
                view._last_selected_turn_index = snap["last_selected_turn_index"]  # type: ignore[assignment]
                view._restored_scroll = snap["restored_scroll"]  # type: ignore[assignment]
            self.pane_views[pid] = view
            return view

        children = []
        if node.first is not None:
            children.append(
                self._build_node(
                    node.first,
                    theme=theme,
                    lang=lang,
                    mascot=mascot,
                    show_thinking=show_thinking,
                    pane_rects=pane_rects,
                    snapshots=snapshots,
                )
            )
        if node.second is not None:
            children.append(
                self._build_node(
                    node.second,
                    theme=theme,
                    lang=lang,
                    mascot=mascot,
                    show_thinking=show_thinking,
                    pane_rects=pane_rects,
                    snapshots=snapshots,
                )
            )
        if node.kind == "horizontal":
            return Horizontal(*children, classes="split-row")
        return Vertical(*children, classes="split-col")

    def sync_all(
        self,
        workspace: WorkspaceManager,
        *,
        has_accounts: bool,
        frame_idx: int,
        spinner: str,
        thinking_key: str = "alt+t",
    ) -> None:
        """Refresh all mounted ChatPaneViews from their PaneState."""
        ids = workspace.pane_ids()
        multi = len(ids) > 1
        index_map = {pid: idx + 1 for idx, pid in enumerate(ids)}
        for pid, view in self.pane_views.items():
            state = workspace.panes.get(pid)
            if state is not None:
                view.sync_view(
                    state,
                    is_focused=(pid == workspace.focused_id),
                    multi_pane=multi,
                    pane_index=index_map.get(pid, 1),
                    has_accounts=has_accounts,
                    frame_idx=frame_idx,
                    spinner=spinner,
                    thinking_key=thinking_key,
                )

    def sync_animated(
        self,
        workspace: WorkspaceManager,
        *,
        has_accounts: bool,
        frame_idx: int,
        spinner: str,
        skip_widgets: set[object] | None = None,
    ) -> None:
        """Refresh only actively streaming or animated-mascot panes during timer ticks."""
        ids = workspace.pane_ids()
        multi = len(ids) > 1
        index_map = {pid: idx + 1 for idx, pid in enumerate(ids)}
        for pid, view in self.pane_views.items():
            if skip_widgets and (view in skip_widgets or view._body in skip_widgets):
                continue
            state = workspace.panes.get(pid)
            if state is None:
                continue
            needs_tick = state.streaming or (not state.messages and state.ephemeral_card is None)
            if needs_tick:
                view.sync_view(
                    state,
                    is_focused=(pid == workspace.focused_id),
                    multi_pane=multi,
                    pane_index=index_map.get(pid, 1),
                    has_accounts=has_accounts,
                    frame_idx=frame_idx,
                    spinner=spinner,
                )
