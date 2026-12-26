"""Zero-popup inline picker for /, @ tag chains, settings menus, and Yes/No confirmations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from rich.cells import cell_len
from rich.text import Span, Text
from textual.widgets import Static

from ..theme import PROVIDERS, RGB, Theme, rich_style

_PICKER_RIGHT_HINT = " ↑↓ select · tab/enter confirm · esc close "
_PICKER_RIGHT_HINT_LEN = cell_len(_PICKER_RIGHT_HINT)


@dataclass(frozen=True, slots=True)
class PickerOption:
    """Single selectable row in the inline picker above the composer."""

    id: str
    label: str
    detail: str = ""
    right_hint: str = ""
    provider: str | None = None
    active: bool = False
    disabled: bool = False
    kind: str = "option"
    payload: Any = None


@dataclass(slots=True)
class PickerModel:
    """State of the inline picker (completion, settings submenu, search results, confirmation)."""

    mode: str
    title: str
    items: list[PickerOption]
    question: str | None = None
    selected: int = 0
    user_navigated: bool = False
    on_accept: Callable[[PickerOption], Any] | None = None
    replace_span: tuple[int, int] | None = None
    is_tag: bool = False


class InlinePicker(Static):
    """Rendered inline directly above the composer hairline without modal popups."""

    def __init__(self, *, theme: Theme) -> None:
        Static.__init__(self, "", id="inline-picker")
        self._app_theme = theme
        self.model: PickerModel | None = None
        self._width: int = 80
        self._visible: bool = False
        self._last_render_sig: tuple[object, ...] | None = None

    def set_width(self, width: int) -> None:
        new_w = max(24, width)
        if new_w == self._width:
            return
        self._width = new_w
        if self.model is not None:
            self.refresh_view()

    def apply_theme(self, theme: Theme) -> None:
        if theme is self._app_theme:
            return
        self._app_theme = theme
        self._last_render_sig = None
        if self.model is not None:
            self.refresh_view()

    def show_model(self, model: PickerModel | None) -> None:
        if model is None or (not model.items and not model.question):
            self.model = None
            self._last_render_sig = None
            if self._visible or self.has_class("visible"):
                self._visible = False
                self.remove_class("visible")
                self.update("")
            return
        self.model = model
        if not self._visible:
            self._visible = True
            self.add_class("visible")
        self.refresh_view()

    def move(self, delta: int) -> None:
        if self.model is None or not self.model.items:
            return
        new_sel = (self.model.selected + delta) % len(self.model.items)
        self.model.user_navigated = True
        if new_sel == self.model.selected:
            return
        self.model.selected = new_sel
        self.refresh_view()

    def current(self) -> PickerOption | None:
        if self.model is None or not self.model.items:
            return None
        idx = max(0, min(self.model.selected, len(self.model.items) - 1))
        self.model.selected = idx
        return self.model.items[idx]

    def refresh_view(self) -> None:
        model = self.model
        if model is None:
            return
        theme = self._app_theme
        cols = self._width
        items = model.items
        max_rows = 8
        if items:
            sel = max(0, min(model.selected, len(items) - 1))
            start = (
                0
                if len(items) <= max_rows
                else max(0, min(sel - max_rows // 2, len(items) - max_rows))
            )
            window = items[start : start + max_rows]
        else:
            sel = 0
            start = 0
            window = []

        sig: tuple[object, ...] = (
            cols,
            theme.name,
            model.title,
            model.question,
            sel,
            start,
            tuple(window),
        )
        if sig == self._last_render_sig:
            return
        self._last_render_sig = sig

        bg_p = theme.bg_picker
        bg_sel = theme.bg_select
        st_bg_p = rich_style(bg_rgb=bg_p)
        st_bg_sel = rich_style(bg_rgb=bg_sel)
        st_muted_p = rich_style(theme.text_muted, bg_p)
        st_muted_sel = rich_style(theme.text_muted, bg_sel)
        st_dim_p = rich_style(theme.text_dim, bg_p)
        st_dim_sel = rich_style(theme.text_dim, bg_sel)
        st_ok_p = rich_style(theme.ok, bg_p)
        st_ok_sel = rich_style(theme.ok, bg_sel)
        st_ptr_sel = rich_style(theme.accent_bright, bg_sel)
        st_lbl_sel = rich_style(theme.accent_bright, bg_sel, bold=True)
        st_lbl_act = rich_style(theme.text, bg_p, bold=True)
        st_lbl_norm = rich_style(theme.text, bg_p)

        lines: list[Text] = []
        if model.question:
            q_line = Text(f" {model.question}", style=rich_style(theme.warn, bg_p, bold=True))
            lines.append(_pad_picker_row(q_line, cols, st_bg_p))
        else:
            hdr_txt = f" {model.title}"
            hdr = Text(hdr_txt, style=rich_style(theme.accent_bright, bg_p, bold=True))
            gap = cols - cell_len(hdr_txt) - _PICKER_RIGHT_HINT_LEN
            if gap >= 2:
                hdr.append(" " * gap, style=st_bg_p)
                hdr.append(_PICKER_RIGHT_HINT, style=st_muted_p)
            lines.append(_pad_picker_row(hdr, cols, st_bg_p))

        if not items:
            empty = Text("   (no matches)", style=rich_style(theme.text_muted, bg_p, italic=True))
            lines.append(_pad_picker_row(empty, cols, st_bg_p))
        else:
            for off, opt in enumerate(window):
                is_sel = (start + off) == sel
                row_bg = bg_sel if is_sel else bg_p
                st_bg = st_bg_sel if is_sel else st_bg_p
                st_muted = st_muted_sel if is_sel else st_muted_p
                chunks: list[str] = []
                spans: list[Span] = []
                pos = 0

                def _push(txt: str, st: object) -> None:
                    nonlocal pos
                    end = pos + len(txt)
                    chunks.append(txt)
                    spans.append(Span(pos, end, st))  # type: ignore[arg-type]
                    pos = end

                _push(" ▸ " if is_sel else "   ", st_ptr_sel if is_sel else st_muted_p)
                if opt.provider and opt.provider in PROVIDERS:
                    p_icon, p_rgb = PROVIDERS[opt.provider]
                    _push(f"{p_icon} ", rich_style(p_rgb, row_bg))
                if opt.disabled:
                    lbl_style = st_muted
                elif is_sel:
                    lbl_style = st_lbl_sel
                elif opt.active:
                    lbl_style = st_lbl_act
                else:
                    lbl_style = st_lbl_norm
                _push(opt.label, lbl_style)
                if opt.detail:
                    det_style = st_muted if opt.disabled else (st_dim_sel if is_sel else st_dim_p)
                    _push(f"  {opt.detail}", det_style)

                right_badge = ""
                if opt.disabled and opt.right_hint:
                    right_badge = f"[{opt.right_hint} · locked] "
                elif opt.disabled:
                    right_badge = "[locked] "
                elif opt.active and opt.right_hint:
                    right_badge = f"✓ {opt.right_hint} "
                elif opt.active:
                    right_badge = "✓ active "
                elif opt.right_hint:
                    right_badge = f"[{opt.right_hint}] "

                plain_so_far = "".join(chunks)
                row_w = (
                    len(plain_so_far)
                    if plain_so_far.isascii() and plain_so_far.isprintable()
                    else cell_len(plain_so_far)
                )
                if right_badge and cols >= 40:
                    badge_w = cell_len(right_badge)
                    badge_style = (
                        (st_ok_sel if is_sel else st_ok_p) if opt.active else st_muted
                    )
                    gap = cols - row_w - badge_w
                    if gap >= 2:
                        _push(" " * gap, st_bg)
                        _push(right_badge, badge_style)
                        row_w += gap + badge_w
                    else:
                        _push(f"  {right_badge}", badge_style)
                        row_w += 2 + badge_w

                pad = cols - row_w
                if pad > 0:
                    _push(" " * pad, st_bg)
                lines.append(Text("".join(chunks), spans=spans))

        self.update(Text("\n").join(lines))


def _pad_picker_row(row: Text, width: int, bg_style_or_rgb: RGB | object) -> Text:
    pad = width - row.cell_len
    if pad > 0:
        st = (
            rich_style(bg_rgb=bg_style_or_rgb)
            if isinstance(bg_style_or_rgb, tuple)
            else bg_style_or_rgb
        )
        row.append(" " * pad, style=st)  # type: ignore[arg-type]
    return row
