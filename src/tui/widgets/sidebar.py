"""Single global animated & scrollable right inspector sidebar."""

from __future__ import annotations

from collections.abc import Callable

from rich.cells import cell_len
from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Static

from ..lang import LanguageBundle
from ..markdown.inline import _truncate_to_cells, _wrap_plain
from ..state import SIDEBAR_TARGET_WIDTH, PaneState
from ..theme import PROVIDERS, Theme, rich_style, sparkline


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
        self._last_sig: tuple[object, ...] | None = None
        self._last_msg_ref: object | None = None
        self._last_first_msg_ref: object | None = None

    def compose(self):
        yield self._content

    def apply_theme_and_lang(self, theme: Theme, lang: LanguageBundle) -> None:
        self._app_theme = theme
        self._lang = lang
        self._last_sig = None

    def animate_open(
        self,
        open_state: bool,
        *,
        on_complete: Callable[[], None] | None = None,
    ) -> None:
        """Toggle the sidebar open or closed atomically without layout-lag hitches."""
        self.is_open = open_state
        target = SIDEBAR_TARGET_WIDTH if open_state else 0
        self._current_width = target
        self.styles.width = target
        if open_state:
            if not self.has_class("visible"):
                self.add_class("visible")
        elif self.has_class("visible"):
            self.remove_class("visible")
        if on_complete is not None:
            on_complete()

    def sync_state(self, state: PaneState) -> None:
        """Render selected turn details or general chat info, stats, sources, and artifacts."""
        theme = self._app_theme
        lang = self._lang
        msgs = state.messages
        n_msgs = len(msgs)
        first_msg = msgs[0] if n_msgs else None
        last_msg = msgs[-1] if n_msgs else None
        sig: tuple[object, ...] = (
            state.chat_id,
            state.chat_title,
            state.account_key,
            state.provider,
            state.project_name,
            state.model,
            state.effort,
            state.temporary,
            state.streaming,
            state.selected_turn_index,
            n_msgs,
            id(first_msg) if first_msg is not None else 0,
            id(last_msg) if last_msg is not None else 0,
            tuple(a.name for a in state.pending_attachments),
            theme.name,
            id(lang),
        )
        if (
            sig == self._last_sig
            and first_msg is self._last_first_msg_ref
            and last_msg is self._last_msg_ref
        ):
            return
        self._last_sig = sig
        self._last_first_msg_ref = first_msg
        self._last_msg_ref = last_msg
        inner_w = max(20, SIDEBAR_TARGET_WIDTH - 4)
        item_w = max(8, inner_w - 5)
        blocks: list[Text] = []
        st_sec = rich_style(theme.accent_bright, bold=True)
        st_rule = rich_style(theme.border)
        st_lbl = rich_style(theme.text_muted)
        st_val_default = rich_style(theme.text_dim)
        st_text = rich_style(theme.text)
        st_link = rich_style(theme.link)
        rule_line = " " + "─" * (inner_w - 1)

        def _section(title: str) -> None:
            if blocks:
                blocks.append(Text(""))
            blocks.append(Text(f" {title}", style=st_sec))
            blocks.append(Text(rule_line, style=st_rule))

        def _kv(label: str, value: str, *, val_style=None) -> None:
            prefix = f" {label}: "
            prefix_w = cell_len(prefix)
            avail = max(8, inner_w - prefix_w)
            wrapped = _wrap_plain(value, avail) if value else ["-"]
            st_val = val_style or st_val_default
            pad_prefix = " " * prefix_w
            for idx, part in enumerate(wrapped):
                row = Text()
                row.append(prefix if idx == 0 else pad_prefix, style=st_lbl)
                row.append(part, style=st_val)
                blocks.append(row)

        sel_idx = state.selected_turn_index
        turns = state.turns() if sel_idx is not None else None
        if sel_idx is not None and turns is not None and 0 <= sel_idx < len(turns):
            user_msg, ai_msgs = turns[sel_idx]
            _section(lang.t("sidebar_turn", index=sel_idx + 1))
            if user_msg is not None:
                preview = " ".join(user_msg.text.split())[:140]
                _kv(lang.t("sidebar_field_prompt"), preview, val_style=st_text)
            for ai in ai_msgs:
                model_str = ai.model or "-"
                if ai.effort:
                    model_str = f"{model_str} ({ai.effort})"
                _kv(lang.t("sidebar_field_model"), model_str, val_style=st_text)
                if ai.metrics:
                    sp = f" {sparkline(ai.metrics.spark, width=6)}" if ai.metrics.spark else ""
                    _kv(
                        lang.t("sidebar_field_speed"),
                        f"{ai.metrics.tokens_per_second:.1f} tok/s · {ai.metrics.duration_seconds:.1f}s ({ai.metrics.token_count} tok){sp}",
                    )
                blocks.append(
                    Text(
                        f" {lang.t('sidebar_sources')}: {len(ai.sources) if ai.sources else lang.t('sidebar_none')}",
                        style=rich_style(theme.ok if ai.sources else theme.text_muted),
                    )
                )
                for src in ai.sources[:12]:
                    blocks.append(
                        Text(
                            f"   ◈ {_truncate_to_cells(src.title or src.url, item_w)}",
                            style=st_link,
                        )
                    )
                if ai.artifacts:
                    blocks.append(
                        Text(
                            f" {lang.t('sidebar_artifacts')}: {len(ai.artifacts)}",
                            style=rich_style(theme.accent_dim),
                        )
                    )
                    for art in ai.artifacts:
                        blocks.append(
                            Text(f"   ▤ {_truncate_to_cells(art.name, item_w)}", style=st_text)
                        )
                if ai.actions:
                    _kv(
                        lang.t("sidebar_actions"),
                        ", ".join(ai.actions),
                        val_style=st_lbl,
                    )
        else:
            _section(lang.t("sidebar_chat"))
            _kv(
                lang.t("sidebar_field_title"),
                state.chat_title or "New Chat",
                val_style=rich_style(theme.text, bold=True),
            )
            provider_key = state.provider or (
                state.account_key.split(":", 1)[0]
                if state.account_key and ":" in state.account_key
                else ""
            )
            icon, _ = PROVIDERS.get(provider_key.strip().lower(), ("●", theme.accent))
            acc_display = f"{icon} {state.account_key}" if state.account_key else "-"
            _kv(lang.t("sidebar_field_account"), acc_display)
            if state.project_name:
                _kv(lang.t("sidebar_field_project"), state.project_name)
            if state.model:
                m_str = f"{state.model} ({state.effort})" if state.effort else state.model
                _kv(lang.t("sidebar_field_model"), m_str)
            if state.temporary:
                _kv(
                    lang.t("sidebar_field_mode"),
                    lang.t("sidebar_mode_incognito"),
                    val_style=rich_style(theme.warn),
                )
            elif state.streaming:
                _kv(
                    lang.t("sidebar_field_mode"),
                    lang.t("sidebar_mode_streaming"),
                    val_style=rich_style(theme.accent_bright),
                )

            all_sources = []
            seen_urls: set[str] = set()
            all_artifacts = []
            latest_metrics = None
            turn_count = 0
            in_turn = False
            for m in msgs:
                if m.role == "user":
                    if in_turn:
                        turn_count += 1
                    in_turn = True
                else:
                    in_turn = True
                    if m.metrics:
                        latest_metrics = m.metrics
                if m.sources:
                    for src in m.sources:
                        u = src.url or src.title
                        if u and u not in seen_urls:
                            seen_urls.add(u)
                            all_sources.append(src)
                if m.artifacts:
                    all_artifacts.extend(m.artifacts)
            if in_turn:
                turn_count += 1

            if n_msgs or latest_metrics:
                _section(lang.t("sidebar_stats"))
                _kv(lang.t("sidebar_field_turns"), str(turn_count))
                if latest_metrics:
                    sp = (
                        f" {sparkline(latest_metrics.spark, width=6)}"
                        if latest_metrics.spark
                        else ""
                    )
                    _kv(
                        lang.t("sidebar_field_speed"),
                        f"{latest_metrics.tokens_per_second:.1f} tok/s · {latest_metrics.duration_seconds:.1f}s{sp}",
                    )

            if state.pending_attachments:
                _section(f"{lang.t('sidebar_attachments')} ({len(state.pending_attachments)})")
                for path in state.pending_attachments:
                    blocks.append(
                        Text(f"   ▤ {_truncate_to_cells(path.name, item_w)}", style=st_text)
                    )

            if all_sources:
                _section(f"{lang.t('sidebar_sources')} ({len(all_sources)})")
                for src in all_sources[:8]:
                    blocks.append(
                        Text(
                            f"   ◈ {_truncate_to_cells(src.title or src.url, item_w)}",
                            style=st_link,
                        )
                    )

            _section(f"{lang.t('sidebar_artifacts')} ({len(all_artifacts)})")
            if not all_artifacts:
                blocks.append(Text(f"   {lang.t('sidebar_none')}", style=st_lbl))
            else:
                for art in all_artifacts:
                    blocks.append(
                        Text(f"   ▤ {_truncate_to_cells(art.name, item_w)}", style=st_text)
                    )

        self._content.update(Text("\n").join(blocks))
