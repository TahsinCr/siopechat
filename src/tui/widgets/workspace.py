"""Recursive 2D split-pane workspace container builder."""

from __future__ import annotations

from textual.containers import Container, Horizontal, Vertical

from ..lang import LanguageBundle
from ..mascot import MascotRenderer
from ..state import SplitNode, WorkspaceManager
from ..theme import Theme
from .chat_pane import ChatPaneView


class WorkspaceGrid(Container):
    """Renders arbitrary nested horizontal/vertical splits up to MAX_PANES=10."""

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
            was_bot = old_view._follow_bottom or prev_max == 0 or old_y >= max(0, prev_max - 3)
            snapshots[pid] = {
                "turn_cache": old_view._turn_cache,
                "last_turn_lines": old_view._last_turn_lines,
                "defer_uncached_turns": old_view._defer_uncached_turns,
                "last_chat_id": old_view._last_chat_id,
                "cache_chat_id": old_view._cache_chat_id,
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
                view._has_left_border = rect[0] > 0
                view._has_top_border = rect[1] > 0
            snap = snapshots.get(pid)
            if snap is not None:
                view._turn_cache = snap["turn_cache"]  # type: ignore[assignment]
                view._last_turn_lines = snap["last_turn_lines"]  # type: ignore[assignment]
                view._defer_uncached_turns = bool(snap["defer_uncached_turns"])
                view._last_chat_id = snap["last_chat_id"]  # type: ignore[assignment]
                view._cache_chat_id = snap["cache_chat_id"]  # type: ignore[assignment]
                view._last_msg_count = snap["last_msg_count"]  # type: ignore[assignment]
                view._last_turn_offsets = snap["last_turn_offsets"]  # type: ignore[assignment]
                view._last_selected_turn_index = snap["last_selected_turn_index"]  # type: ignore[assignment]
                view._restored_scroll = snap["restored_scroll"]  # type: ignore[assignment]
            self.pane_views[pid] = view
            return view

        children = [
            self._build_node(
                child,
                theme=theme,
                lang=lang,
                mascot=mascot,
                show_thinking=show_thinking,
                pane_rects=pane_rects,
                snapshots=snapshots,
            )
            for child in node.children
        ]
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
        thinking_key: str,
        prompt_collapse_key: str = "ctrl+r",
        available_update_version: str | None = None,
        backend_version: str | None = None,
        backend_update_version: str | None = None,
        swap_source_pane_id: str | None = None,
        swap_target_pane_id: str | None = None,
        pane_id: str | None = None,
        animated_only: bool = False,
        skip_widgets: set[object] | None = None,
    ) -> None:
        """Sync all views or restrict a frame to panes that can have changed."""
        ids = workspace.pane_ids()
        multi = len(ids) > 1
        for index, pid in enumerate(ids, 0):
            if pane_id is not None and pid != pane_id:
                continue
            view = self.pane_views.get(pid)
            state = workspace.panes.get(pid)
            if view is None or state is None:
                continue
            if skip_widgets and (view in skip_widgets or view._body in skip_widgets):
                continue
            if animated_only and not (
                state.streaming or (not state.messages and state.ephemeral_card is None)
            ):
                continue
            swap_role = (
                "source"
                if pid == swap_source_pane_id
                else "target"
                if pid == swap_target_pane_id
                else None
            )
            view.sync_view(
                state,
                is_focused=pid == workspace.focused_id,
                multi_pane=multi,
                pane_index=index,
                swap_role=swap_role,
                has_accounts=has_accounts,
                frame_idx=frame_idx,
                spinner=spinner,
                thinking_key=thinking_key,
                prompt_collapse_key=prompt_collapse_key,
                available_update_version=available_update_version,
                backend_version=backend_version,
                backend_update_version=backend_update_version,
            )
