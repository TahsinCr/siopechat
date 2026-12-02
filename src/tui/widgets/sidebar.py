"""Single global animated & scrollable right inspector sidebar."""

from __future__ import annotations

from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Static

from ..lang import LanguageBundle
from ..state import SIDEBAR_TARGET_WIDTH, PaneState
from ..theme import Theme, rich_style


class RightSidebar(VerticalScroll):
    """Smooth step-animated right inspector displaying chat info, attachments, artifacts, or selected turn."""

    can_focus = False

    def __init__(self, *, theme: Theme, lang: LanguageBundle) -> None:
        VerticalScroll.__init__(self, id="right-sidebar")
        self._app_theme = theme
        self._lang = lang
        self._content = Static("")
        self.is_open = False
        self._current_width = 0

    def compose(self):
        yield self._content

    def apply_theme_and_lang(self, theme: Theme, lang: LanguageBundle) -> None:
        self._app_theme = theme
        self._lang = lang

    def step_animation(self) -> bool:
        """Advance stepped slide width animation cleanly; returns True if width changed."""
        target = SIDEBAR_TARGET_WIDTH if self.is_open else 0
        if self._current_width == target:
            if not self.is_open and self.has_class("visible"):
                self.remove_class("visible")
            return False
        if self.is_open and not self.has_class("visible"):
            self.add_class("visible")
        step = 19
        if self._current_width < target:
            self._current_width = min(target, self._current_width + step)
        else:
            self._current_width = max(target, self._current_width - step)
        self.styles.width = self._current_width
        if self._current_width == 0 and not self.is_open:
            self.remove_class("visible")
        return True

    def sync_state(self, state: PaneState) -> None:
        """Render either selected turn details or general chat info + pending attachments + artifacts."""
        theme = self._app_theme
        lang = self._lang
        blocks: list[Text] = [
            Text(f" {lang.t('sidebar_title')}", style=rich_style(theme.accent_bright, bold=True)),
            Text("─" * 34, style=rich_style(theme.border)),
        ]

        turns = state.turns()
        sel_idx = state.selected_turn_index
        if sel_idx is not None and 0 <= sel_idx < len(turns):
            user_msg, ai_msgs = turns[sel_idx]
            blocks.append(
                Text(
                    f" {lang.t('sidebar_turn', index=sel_idx)}",
                    style=rich_style(theme.accent, bold=True),
                )
            )
            if user_msg is not None:
                preview = " ".join(user_msg.text.split())[:72]
                blocks.append(Text(f" Prompt: {preview}", style=rich_style(theme.text_dim)))
            for ai in ai_msgs:
                blocks.append(
                    Text(
                        f" Model: {ai.model or '-'} ({ai.effort or 'default'})",
                        style=rich_style(theme.text),
                    )
                )
                if ai.metrics:
                    blocks.append(
                        Text(
                            f" Speed: {ai.metrics.tokens_per_second:.1f} tok/s · {ai.metrics.duration_seconds:.1f}s ({ai.metrics.token_count} tok)",
                            style=rich_style(theme.text_dim),
                        )
                    )
                blocks.append(
                    Text(
                        f" {lang.t('sidebar_sources')}: {len(ai.sources)} {'✓' if ai.sources else 'none'}",
                        style=rich_style(theme.ok if ai.sources else theme.text_muted),
                    )
                )
                for src in ai.sources:
                    blocks.append(
                        Text(f"   ◈ {src.title or src.url}", style=rich_style(theme.link))
                    )
                blocks.append(
                    Text(
                        f" {lang.t('sidebar_artifacts')}: {len(ai.artifacts)}",
                        style=rich_style(theme.accent_dim),
                    )
                )
                for art in ai.artifacts:
                    blocks.append(Text(f"   ▤ {art.name}", style=rich_style(theme.text)))
                if ai.actions:
                    blocks.append(
                        Text(
                            f" {lang.t('sidebar_actions')}: {', '.join(ai.actions)}",
                            style=rich_style(theme.text_muted),
                        )
                    )
        else:
            blocks.append(
                Text(f" {lang.t('sidebar_chat')}", style=rich_style(theme.accent, bold=True))
            )
            blocks.append(
                Text(f" Title: {state.chat_title or 'Welcome'}", style=rich_style(theme.text))
            )
            blocks.append(
                Text(f" Account: {state.account_key or '-'}", style=rich_style(theme.text_dim))
            )
            if state.project_name:
                blocks.append(
                    Text(f" Project: {state.project_name}", style=rich_style(theme.text_dim))
                )
            if state.temporary:
                blocks.append(Text(" Mode: Incognito", style=rich_style(theme.warn)))

            if state.pending_attachments:
                blocks.append(Text(""))
                blocks.append(
                    Text(
                        f" {lang.t('sidebar_attachments')} ({len(state.pending_attachments)})",
                        style=rich_style(theme.accent, bold=True),
                    )
                )
                for path in state.pending_attachments:
                    blocks.append(Text(f"   ▤ {path.name}", style=rich_style(theme.text)))

            all_artifacts = []
            for m in state.messages:
                all_artifacts.extend(m.artifacts)
            blocks.append(Text(""))
            blocks.append(
                Text(
                    f" {lang.t('sidebar_artifacts')} ({len(all_artifacts)})",
                    style=rich_style(theme.accent, bold=True),
                )
            )
            if not all_artifacts:
                blocks.append(Text("   (none)", style=rich_style(theme.text_muted)))
            else:
                for art in all_artifacts:
                    blocks.append(Text(f"   ▤ {art.name}", style=rich_style(theme.text)))

        self._content.update(Text("\n").join(blocks))
