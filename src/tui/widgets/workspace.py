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
        mascot_mode: str,
        show_thinking: bool,
    ) -> None:
        """Rebuild widget hierarchy when splits change cleanly without losing PaneState."""
        await self.remove_children()
        self.pane_views.clear()
        root_widget = self._build_node(
            workspace.root,
            theme=theme,
            lang=lang,
            mascot=mascot,
            mascot_mode=mascot_mode,
            show_thinking=show_thinking,
        )
        await self.mount(root_widget)

    def _build_node(
        self,
        node: SplitNode,
        *,
        theme: Theme,
        lang: LanguageBundle,
        mascot: MascotRenderer,
        mascot_mode: str,
        show_thinking: bool,
    ):
        if node.kind == "leaf":
            pid = node.pane_id or "pane_1"
            view = ChatPaneView(
                pid,
                theme=theme,
                lang=lang,
                mascot=mascot,
                mascot_mode=mascot_mode,
                show_thinking=show_thinking,
            )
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
                    mascot_mode=mascot_mode,
                    show_thinking=show_thinking,
                )
            )
        if node.second is not None:
            children.append(
                self._build_node(
                    node.second,
                    theme=theme,
                    lang=lang,
                    mascot=mascot,
                    mascot_mode=mascot_mode,
                    show_thinking=show_thinking,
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
                )

    def sync_animated(
        self,
        workspace: WorkspaceManager,
        *,
        has_accounts: bool,
        frame_idx: int,
        spinner: str,
        mascot_mode: str,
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
            needs_tick = state.streaming or (
                not state.messages and state.ephemeral_card is None and mascot_mode != "off"
            )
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
