"""Pure Rich rendering helpers for chat pane headers, welcome mascot, loading states, and turn caches."""

from __future__ import annotations

from functools import lru_cache

from rich.text import Text
from siopechat_backend import MessageRecord

from .. import __version__
from ..lang import LanguageBundle
from ..markdown import indent_lines, render_turn_pair_lines
from ..markdown.inline import _wrap_plain
from ..mascot import MascotRenderer
from ..state import PaneState
from ..theme import PROVIDERS, RGB, Theme, rich_style

TurnCache = dict[
    tuple[object, ...],
    tuple[MessageRecord | None, list[MessageRecord], list[Text]],
]


def _msg_cache_token(msg: MessageRecord | None) -> tuple[object, ...]:
    if msg is None:
        return (None,)
    return (getattr(msg, "chat_id", None), getattr(msg, "id", None), id(msg))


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
    thinking_key: str = "ctrl+x r",
    prompt_collapse_key: str = "ctrl+r",
) -> tuple[object, ...]:
    return (
        idx,
        _msg_cache_token(u_msg),
        tuple(_msg_cache_token(m) for m in ai_msgs),
        col_width,
        left_pad,
        theme_name,
        provider,
        selected,
        collapse_prompts,
        show_thinking,
        thinking_key,
        prompt_collapse_key,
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
    prompt_expand_hint: str = "",
    prompt_collapse_hint: str = "",
    thinking_key: str = "ctrl+x r",
    prompt_collapse_key: str = "ctrl+r",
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
            thinking_key=thinking_key,
            prompt_collapse_key=prompt_collapse_key,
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
            prompt_expand_hint=prompt_expand_hint,
            prompt_collapse_hint=prompt_collapse_hint,
        )
        cache[key] = (u_msg, ai_msgs, indent_lines(turn_lines, left_pad))
    return cache


def build_pane_header_text(
    state: PaneState,
    theme: Theme,
    *,
    is_focused: bool,
    pane_index: int,
    spinner: str,
    multi_pane: bool = True,
    swap_role: str | None = None,
) -> Text:
    hdr = Text()
    if multi_pane:
        if swap_role == "source":
            hdr.append(" ⇄ ", style=rich_style(theme.warn, bold=True))
            hdr.append(f"#{pane_index} ", style=rich_style(theme.warn, bold=True))
        elif swap_role == "target":
            hdr.append(" ◎ ", style=rich_style(theme.accent_bright, bold=True))
            hdr.append(f"#{pane_index} ", style=rich_style(theme.accent_bright, bold=True))
        else:
            hdr.append(
                " ● " if is_focused else " ○ ",
                style=rich_style(theme.accent if is_focused else theme.text_muted),
            )
            hdr.append(
                f"#{pane_index} ",
                style=rich_style(theme.accent_dim if is_focused else theme.text_muted),
            )
    else:
        hdr.append(" ")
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
    return hdr


def build_loading_lines(
    loading_source: str | None,
    *,
    pane_w: int,
    pane_h: int,
    spinner: str,
    theme: Theme,
    lang: LanguageBundle,
) -> list[Text]:
    msg_key = (
        "loading_from_db"
        if loading_source == "db"
        else "loading_branch"
        if loading_source == "branch"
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
    return rows


@lru_cache(maxsize=16)
def _welcome_static_layout(
    *,
    palette: tuple[RGB, RGB, RGB, RGB, RGB, RGB],
    no_accounts_hint: str,
    account_key: str | None,
    provider: str,
    project_name: str | None,
    temporary: bool,
    has_accounts: bool,
    available_update_version: str | None,
    backend_update_version: str | None,
) -> tuple[Text, tuple[Text, ...], tuple[Text, ...], int]:
    accent_bright, text_muted, warn, accent, text_dim, accent_dim = palette
    title_line = Text()
    title_line.append("SiopeChat", style=rich_style(accent_bright, bold=True))
    title_line.append(f"  v{__version__}", style=rich_style(text_muted))
    # Priority rule: SiopeChat update overrides Backend update; backend-only shown in muted gray.
    if available_update_version:
        title_line.append(
            f"  !new v{available_update_version}",
            style=rich_style(accent_bright, bold=True),
        )
    elif backend_update_version:
        title_line.append(
            f"  backend !new v{backend_update_version}",
            style=rich_style(text_muted),
        )

    meta_lines: list[Text] = []
    if not has_accounts:
        for ln in _wrap_plain(no_accounts_hint, 44):
            meta_lines.append(Text(ln, style=rich_style(warn)))
    else:
        if account_key:
            short_acc = account_key.split(":", 1)[-1] if ":" in account_key else account_key
            acc_line = Text()
            icon, p_rgb = PROVIDERS.get(provider, ("●", accent))
            acc_line.append(f"{icon} ", style=rich_style(p_rgb))
            acc_line.append(short_acc, style=rich_style(text_dim))
            meta_lines.append(acc_line)
        if project_name:
            meta_lines.append(Text(f"◇ {project_name}", style=rich_style(text_dim)))
        if temporary:
            meta_lines.append(Text("◌ Temp Chat", style=rich_style(warn)))

    def _hint_row(cmds: tuple[str, ...]) -> Text:
        row = Text()
        st_slash = rich_style(accent_dim)
        st_cmd = rich_style(text_muted)
        for idx, c in enumerate(cmds):
            if idx > 0:
                row.append("  ")
            row.append("/", style=st_slash)
            row.append(c, style=st_cmd)
        return row

    hint_1 = _hint_row(("model", "chat-list", "project", "panel-split"))
    hint_2 = _hint_row(("schedule", "theme", "sync", "account", "help"))

    info_lines: list[Text] = [title_line, Text("")]
    if meta_lines:
        info_lines.extend(meta_lines)
        info_lines.append(Text(""))
    info_lines.extend([hint_1, hint_2])
    info_w = max((ln.cell_len for ln in info_lines), default=20)
    return title_line, tuple(meta_lines), tuple(info_lines), info_w


def build_welcome_lines(
    state: PaneState,
    *,
    theme: Theme,
    lang: LanguageBundle,
    mascot: MascotRenderer,
    width: int,
    height: int,
    has_accounts: bool,
    frame_idx: int,
    available_update_version: str | None = None,
    backend_version: str | None = None,
    backend_update_version: str | None = None,
) -> list[Text]:
    del backend_version
    title_line, meta_lines, info_lines, info_w = _welcome_static_layout(
        palette=(
            theme.accent_bright,
            theme.text_muted,
            theme.warn,
            theme.accent,
            theme.text_dim,
            theme.accent_dim,
        ),
        no_accounts_hint="" if has_accounts else lang.t("no_accounts_hint"),
        account_key=state.account_key,
        provider=state.provider,
        project_name=state.project_name,
        temporary=state.temporary,
        has_accounts=has_accounts,
        available_update_version=available_update_version,
        backend_update_version=backend_update_version,
    )

    mascot_size = mascot.size_for(width, height)
    if mascot_size == "hero":
        mw, mh = mascot.dimensions("hero")
        if mw + 3 + info_w > width - 2 or mh > height:
            mascot_size = mascot.size_for(min(width, 76), min(height, 20))
    if mascot_size is not None:
        mw, mh = mascot.dimensions(mascot_size)
        if mw + 3 + info_w > width - 2 or mh > height:
            mascot_size = None

    content_lines: list[Text] = []
    if mascot_size is not None:
        m_lines = mascot.render_rich(frame_idx, theme.mascot, size=mascot_size)
        mw, mh = mascot.dimensions(mascot_size)
        block_h = max(mh, len(info_lines))
        m_top = (block_h - mh) // 2
        i_top = (block_h - len(info_lines)) // 2
        gap = 3
        total_w = mw + gap + info_w
        left_pad = max(1, (width - total_w) // 2)
        left_str = " " * left_pad
        blank_m = " " * mw
        gap_str = " " * gap

        for r in range(block_h):
            m_idx = r - m_top
            i_idx = r - i_top
            row = Text(left_str)
            if 0 <= m_idx < mh:
                ml = m_lines[m_idx]
                row.append_text(ml)
                rem = mw - ml.cell_len
                if rem > 0:
                    row.append(" " * rem)
            else:
                row.append(blank_m)
            row.append(gap_str)
            if 0 <= i_idx < len(info_lines):
                row.append_text(info_lines[i_idx])
            content_lines.append(row)
    else:
        compact_title = Text()
        compact_title.append_text(mascot.mini_badge(frame_idx, theme.mascot))
        compact_title.append("  ")
        compact_title.append_text(title_line)
        compact_lines: list[Text] = [compact_title, Text(""), *meta_lines]
        if meta_lines:
            compact_lines.append(Text(""))
        compact_lines.extend(info_lines[-2:])
        block_w = min(max(10, width - 2), max((ln.cell_len for ln in compact_lines), default=10))
        left_str = " " * max(1, (width - block_w) // 2)
        for ln in compact_lines:
            row = Text(left_str)
            row.append_text(ln)
            content_lines.append(row)

    top_pad = max(0, (height - len(content_lines)) // 2)
    return [Text("") for _ in range(top_pad)] + content_lines
