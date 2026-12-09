"""Zero-popup inline picker for /, @ tag chains, settings menus, and Yes/No confirmations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual.widgets import Static

from ..theme import PROVIDERS, Theme, rich_style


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

    def set_width(self, width: int) -> None:
        self._width = max(24, width)
        if self.model is not None:
            self.refresh_view()

    def apply_theme(self, theme: Theme) -> None:
        self._app_theme = theme
        self.refresh_view()

    def show_model(self, model: PickerModel | None) -> None:
        self.model = model
        if model is None or (not model.items and not model.question):
            self.remove_class("visible")
            self.update("")
        else:
            self.add_class("visible")
            self.refresh_view()

    def move(self, delta: int) -> None:
        if self.model is None or not self.model.items:
            return
        self.model.selected = (self.model.selected + delta) % len(self.model.items)
        self.model.user_navigated = True
        self.refresh_view()

    def current(self) -> PickerOption | None:
        if self.model is None or not self.model.items:
            return None
        idx = max(0, min(self.model.selected, len(self.model.items) - 1))
        self.model.selected = idx
        return self.model.items[idx]

    def refresh_view(self) -> None:
        if self.model is None:
            return
        theme = self._app_theme
        cols = self._width
        bg_p = theme.bg_picker
        lines: list[Text] = []
        hdr = Text(f" {self.model.title}", style=rich_style(theme.accent_bright, bg_p, bold=True))
        if self.model.question:
            q_line = Text(f" {self.model.question}", style=rich_style(theme.warn, bg_p, bold=True))
            lines.append(_pad_picker_row(q_line, cols, bg_p))
        else:
            right_hint = " ↑↓ select · tab/enter confirm · esc close "
            gap = cols - hdr.cell_len - cell_len(right_hint)
            if gap >= 2:
                hdr.append(" " * gap, style=rich_style(bg_rgb=bg_p))
                hdr.append(right_hint, style=rich_style(theme.text_muted, bg_p))
            lines.append(_pad_picker_row(hdr, cols, bg_p))

        max_rows = 8
        items = self.model.items
        if not items:
            empty = Text("   (no matches)", style=rich_style(theme.text_muted, bg_p, italic=True))
            lines.append(_pad_picker_row(empty, cols, bg_p))
        else:
            sel = max(0, min(self.model.selected, len(items) - 1))
            start = (
                0
                if len(items) <= max_rows
                else max(0, min(sel - max_rows // 2, len(items) - max_rows))
            )
            window = items[start : start + max_rows]
            for off, opt in enumerate(window):
                is_sel = (start + off) == sel
                row_bg = theme.bg_select if is_sel else bg_p
                row = Text(style=rich_style(theme.text, row_bg))
                row.append(
                    " ▸ " if is_sel else "   ",
                    style=rich_style(theme.accent_bright if is_sel else theme.text_muted, row_bg),
                )
                if opt.provider and opt.provider in PROVIDERS:
                    p_icon, p_rgb = PROVIDERS[opt.provider]
                    row.append(f"{p_icon} ", style=rich_style(p_rgb, row_bg))
                row.append(
                    opt.label,
                    style=rich_style(
                        theme.text_muted
                        if opt.disabled
                        else (theme.accent_bright if is_sel else theme.text),
                        row_bg,
                        bold=(is_sel or opt.active) and not opt.disabled,
                    ),
                )
                if opt.detail:
                    row.append(
                        f"  {opt.detail}",
                        style=rich_style(
                            theme.text_muted if opt.disabled else theme.text_dim, row_bg
                        ),
                    )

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

                if right_badge and cols >= 40:
                    gap = cols - row.cell_len - cell_len(right_badge)
                    if gap >= 2:
                        row.append(" " * gap, style=rich_style(bg_rgb=row_bg))
                        row.append(
                            right_badge,
                            style=rich_style(theme.ok if opt.active else theme.text_muted, row_bg),
                        )
                    else:
                        row.append(
                            f"  {right_badge}",
                            style=rich_style(theme.ok if opt.active else theme.text_muted, row_bg),
                        )
                lines.append(_pad_picker_row(row, cols, row_bg))

        rendered = Text("\n").join(lines)
        self.update(rendered)


def _pad_picker_row(row: Text, width: int, bg_rgb: tuple[int, int, int]) -> Text:
    pad = max(0, width - row.cell_len)
    if pad > 0:
        row.append(" " * pad, style=rich_style(bg_rgb=bg_rgb))
    return row
