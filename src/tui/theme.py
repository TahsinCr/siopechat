"""Theme system, provider badges, sparklines, and Textual CSS generation for SiopeChat v2."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from rich.style import Style

RGB = tuple[int, int, int]

_SPARK_BLOCKS = "▁▂▃▄▅▆▇█"


@lru_cache(maxsize=256)
def rgb_hex(rgb: RGB | None, fallback: str = "transparent") -> str:
    """Format an RGB tuple as #rrggbb for Textual CSS or Rich."""
    if rgb is None:
        return fallback
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


@lru_cache(maxsize=512)
def rich_style(
    fg_rgb: RGB | None = None,
    bg_rgb: RGB | None = None,
    *,
    bold: bool = False,
    italic: bool = False,
    dim: bool = False,
    underline: bool = False,
    strike: bool = False,
) -> Style:
    """Create a Rich Style from theme RGB tuples."""
    return Style(
        color=rgb_hex(fg_rgb) if fg_rgb is not None else None,
        bgcolor=rgb_hex(bg_rgb) if bg_rgb is not None else None,
        bold=bold,
        italic=italic,
        dim=dim,
        underline=underline,
        strike=strike,
    )


def sparkline(values: list[float] | tuple[float, ...], width: int = 8) -> str:
    """Render compact Unicode block sparkline for token throughput."""
    if width <= 0 or not values:
        return ""
    slice_vals = list(values[-width:])
    lo = min(slice_vals)
    hi = max(slice_vals)
    span = hi - lo
    out: list[str] = []
    for v in slice_vals:
        norm = 0.5 if span <= 1e-9 else (v - lo) / span
        idx = max(0, min(7, int(round(norm * 7))))
        out.append(_SPARK_BLOCKS[idx])
    return "".join(out)


@dataclass(frozen=True, slots=True)
class Theme:
    """Color palette and mascot theme tokens matching tui_preview aesthetics."""

    name: str
    label: str
    bg_base: RGB | None
    bg_user: RGB
    bg_code: RGB
    bg_picker: RGB
    bg_select: RGB
    border: RGB
    border_focus: RGB
    text: RGB
    text_dim: RGB
    text_muted: RGB
    accent: RGB
    accent_bright: RGB
    accent_dim: RGB
    ok: RGB
    warn: RGB
    err: RGB
    tag: RGB
    link: RGB
    mascot: dict[str, RGB]


_AMETHYST_MASCOT: dict[str, RGB] = {
    "primary": (215, 135, 255),
    "dim": (135, 95, 175),
    "white": (238, 238, 238),
    "gray": (158, 158, 158),
}

THEMES: dict[str, Theme] = {
    "amethyst": Theme(
        name="amethyst",
        label="Amethyst (Eflatun Native)",
        bg_base=None,
        bg_user=(48, 48, 48),
        bg_code=(38, 38, 38),
        bg_picker=(48, 48, 48),
        bg_select=(95, 95, 135),
        border=(68, 68, 68),
        border_focus=(175, 135, 255),
        text=(218, 218, 218),
        text_dim=(138, 138, 138),
        text_muted=(108, 108, 108),
        accent=(175, 135, 255),
        accent_bright=(215, 175, 255),
        accent_dim=(135, 95, 175),
        ok=(135, 215, 135),
        warn=(215, 175, 95),
        err=(255, 135, 175),
        tag=(130, 215, 255),
        link=(120, 195, 255),
        mascot=_AMETHYST_MASCOT,
    ),
    "amethyst-obsidian": Theme(
        name="amethyst-obsidian",
        label="Amethyst Obsidian (Deep Purple)",
        bg_base=None,
        bg_user=(24, 20, 38),
        bg_code=(20, 17, 32),
        bg_picker=(22, 18, 35),
        bg_select=(43, 33, 72),
        border=(52, 43, 79),
        border_focus=(183, 148, 244),
        text=(236, 234, 244),
        text_dim=(154, 143, 184),
        text_muted=(104, 94, 134),
        accent=(192, 132, 252),
        accent_bright=(216, 180, 254),
        accent_dim=(107, 82, 153),
        ok=(134, 212, 155),
        warn=(234, 179, 8),
        err=(244, 114, 142),
        tag=(125, 211, 252),
        link=(147, 197, 253),
        mascot=_AMETHYST_MASCOT,
    ),
    "amethyst-clear": Theme(
        name="amethyst-clear",
        label="Amethyst Clear (Transparent)",
        bg_base=None,
        bg_user=(48, 48, 48),
        bg_code=(38, 38, 38),
        bg_picker=(48, 48, 48),
        bg_select=(95, 95, 135),
        border=(68, 68, 68),
        border_focus=(175, 135, 255),
        text=(218, 218, 218),
        text_dim=(138, 138, 138),
        text_muted=(108, 108, 108),
        accent=(175, 135, 255),
        accent_bright=(215, 175, 255),
        accent_dim=(135, 95, 175),
        ok=(135, 215, 135),
        warn=(215, 175, 95),
        err=(255, 135, 175),
        tag=(130, 215, 255),
        link=(120, 195, 255),
        mascot=_AMETHYST_MASCOT,
    ),
    "original": Theme(
        name="original",
        label="Original (SiopeChat Mint)",
        bg_base=None,
        bg_user=(23, 28, 34),
        bg_code=(19, 23, 29),
        bg_picker=(21, 26, 32),
        bg_select=(29, 52, 49),
        border=(42, 50, 60),
        border_focus=(61, 235, 175),
        text=(235, 241, 239),
        text_dim=(155, 168, 168),
        text_muted=(98, 112, 114),
        accent=(61, 235, 175),
        accent_bright=(134, 245, 206),
        accent_dim=(26, 121, 97),
        ok=(110, 231, 183),
        warn=(245, 189, 65),
        err=(248, 113, 113),
        tag=(96, 196, 255),
        link=(125, 211, 252),
        mascot={
            "primary": (61, 235, 175),
            "dim": (26, 121, 97),
            "white": (248, 251, 249),
            "gray": (155, 168, 168),
        },
    ),
    "neon": Theme(
        name="neon",
        label="Neon (Electric Mint)",
        bg_base=None,
        bg_user=(18, 24, 34),
        bg_code=(15, 20, 29),
        bg_picker=(16, 22, 32),
        bg_select=(21, 56, 54),
        border=(36, 48, 66),
        border_focus=(74, 255, 194),
        text=(240, 246, 252),
        text_dim=(164, 174, 196),
        text_muted=(98, 108, 130),
        accent=(74, 255, 194),
        accent_bright=(156, 255, 222),
        accent_dim=(18, 138, 128),
        ok=(74, 255, 194),
        warn=(250, 204, 21),
        err=(255, 107, 139),
        tag=(99, 202, 255),
        link=(125, 211, 252),
        mascot={
            "primary": (74, 255, 194),
            "dim": (18, 138, 128),
            "white": (255, 255, 255),
            "gray": (182, 188, 208),
        },
    ),
    "cyber": Theme(
        name="cyber",
        label="Cyber (Electric Blue)",
        bg_base=None,
        bg_user=(21, 26, 42),
        bg_code=(17, 21, 35),
        bg_picker=(19, 24, 39),
        bg_select=(29, 46, 82),
        border=(44, 54, 84),
        border_focus=(88, 207, 255),
        text=(235, 244, 255),
        text_dim=(156, 166, 204),
        text_muted=(98, 108, 144),
        accent=(88, 207, 255),
        accent_bright=(162, 228, 255),
        accent_dim=(31, 103, 191),
        ok=(110, 231, 183),
        warn=(251, 191, 36),
        err=(248, 113, 133),
        tag=(192, 132, 252),
        link=(162, 228, 255),
        mascot={
            "primary": (88, 207, 255),
            "dim": (31, 103, 191),
            "white": (241, 250, 255),
            "gray": (176, 160, 225),
        },
    ),
    "sunset": Theme(
        name="sunset",
        label="Sunset (Rose Plum)",
        bg_base=None,
        bg_user=(34, 22, 34),
        bg_code=(28, 19, 28),
        bg_picker=(31, 20, 31),
        bg_select=(68, 32, 56),
        border=(68, 44, 64),
        border_focus=(255, 118, 164),
        text=(248, 236, 240),
        text_dim=(194, 152, 170),
        text_muted=(128, 94, 112),
        accent=(255, 118, 164),
        accent_bright=(255, 176, 204),
        accent_dim=(158, 57, 120),
        ok=(134, 212, 155),
        warn=(251, 191, 96),
        err=(255, 107, 129),
        tag=(251, 191, 96),
        link=(147, 197, 253),
        mascot={
            "primary": (255, 118, 164),
            "dim": (158, 57, 120),
            "white": (255, 240, 229),
            "gray": (217, 160, 176),
        },
    ),
    "serika": Theme(
        name="serika",
        label="Serika Dark (TapType Amber)",
        bg_base=None,
        bg_user=(38, 39, 44),
        bg_code=(32, 33, 38),
        bg_picker=(35, 36, 41),
        bg_select=(64, 56, 34),
        border=(60, 62, 70),
        border_focus=(226, 183, 20),
        text=(235, 232, 224),
        text_dim=(164, 160, 150),
        text_muted=(108, 105, 98),
        accent=(226, 183, 20),
        accent_bright=(245, 212, 92),
        accent_dim=(138, 109, 24),
        ok=(134, 212, 155),
        warn=(245, 158, 11),
        err=(224, 108, 117),
        tag=(130, 195, 255),
        link=(147, 197, 253),
        mascot={
            "primary": (226, 183, 20),
            "dim": (138, 109, 24),
            "white": (235, 232, 224),
            "gray": (148, 144, 134),
        },
    ),
    "amber": Theme(
        name="amber",
        label="Amber (Yellow-Orange Native)",
        bg_base=None,
        bg_user=(48, 42, 34),
        bg_code=(38, 34, 28),
        bg_picker=(44, 39, 32),
        bg_select=(115, 80, 35),
        border=(76, 64, 48),
        border_focus=(255, 175, 65),
        text=(235, 226, 210),
        text_dim=(170, 152, 126),
        text_muted=(120, 106, 86),
        accent=(255, 165, 55),
        accent_bright=(255, 210, 95),
        accent_dim=(175, 105, 35),
        ok=(135, 215, 135),
        warn=(255, 210, 80),
        err=(255, 120, 110),
        tag=(255, 195, 90),
        link=(130, 200, 255),
        mascot={
            "primary": (255, 165, 55),
            "dim": (175, 105, 35),
            "white": (248, 240, 224),
            "gray": (168, 152, 128),
        },
    ),
}

DEFAULT_THEME: str = "amethyst"

PROVIDERS: dict[str, tuple[str, RGB]] = {
    "chatgpt": ("◎", (116, 170, 156)),
    "gemini": ("✦", (138, 180, 248)),
    "claude": ("✳", (224, 160, 128)),
    "grok": ("𝕏", (196, 181, 253)),
}


def get_theme(name: str | None) -> Theme:
    """Resolve a named theme or fall back cleanly to DEFAULT_THEME."""
    if name and name in THEMES:
        return THEMES[name]
    return THEMES[DEFAULT_THEME]


def build_tcss(theme: Theme) -> str:
    """Generate clean OpenCode/tui_preview Textual CSS rules preserving terminal background."""
    bg_base = rgb_hex(theme.bg_base, "ansi_default")
    bg_picker = rgb_hex(theme.bg_picker)
    bg_select = rgb_hex(theme.bg_select)
    border = rgb_hex(theme.border)
    border_focus = rgb_hex(theme.border_focus)
    text_fg = rgb_hex(theme.text)
    accent = rgb_hex(theme.accent)
    accent_bright = rgb_hex(theme.accent_bright)
    accent_dim = rgb_hex(theme.accent_dim)

    return f"""
Screen {{
    background: {bg_base};
    color: {text_fg};
    layout: vertical;
}}

Screen > .screen--selection {{
    background: {bg_select};
}}

#main-row {{
    width: 100%;
    height: 1fr;
    layout: horizontal;
    background: {bg_base};
}}

#workspace {{
    width: 1fr;
    height: 100%;
    background: {bg_base};
}}

.split-row {{
    width: 1fr;
    height: 1fr;
    layout: horizontal;
    background: {bg_base};
}}

.split-col {{
    width: 1fr;
    height: 1fr;
    layout: vertical;
    background: {bg_base};
}}

ChatPaneView {{
    width: 1fr;
    height: 1fr;
    padding: 0;
    background: {bg_base};
    border: none;
}}

ChatPaneView .pane-split-row {{
    width: 1fr;
    height: 1fr;
    background: {bg_base};
}}

ChatPaneView VerticalScroll {{
    width: 1fr;
    height: 100%;
    padding: 0;
    background: {bg_base};
    scrollbar-background: {bg_base};
    scrollbar-background-hover: {bg_base};
    scrollbar-background-active: {bg_base};
    scrollbar-color: {border};
    scrollbar-color-hover: {accent_dim};
    scrollbar-color-active: {accent};
    scrollbar-size-vertical: 1;
}}

ChatPaneView Static, ChatPaneView ChatBodyView, ChatPaneView TurnMinimap {{
    background: {bg_base};
}}

ChatPaneView.pane-bordered {{
    border-left: solid {border};
}}

ChatPaneView.pane-bordered-focus {{
    border-left: solid {border_focus};
}}

ChatPaneView.pane-bordered-top .pane-mini-hdr {{
    border-top: solid {border};
}}

ChatPaneView.pane-bordered-top-focus .pane-mini-hdr {{
    border-top: solid {border_focus};
}}

RightSidebar {{
    width: 0;
    height: 100%;
    background: {bg_base};
    border-left: solid {border};
    display: none;
    scrollbar-background: {bg_base};
    scrollbar-background-hover: {bg_base};
    scrollbar-background-active: {bg_base};
    scrollbar-color: {border};
    scrollbar-color-hover: {accent_dim};
    scrollbar-color-active: {accent};
    scrollbar-size-vertical: 1;
}}

RightSidebar > Static {{
    background: {bg_base};
}}

RightSidebar.visible {{
    display: block;
}}

InlinePicker {{
    width: 100%;
    height: auto;
    max-height: 14;
    background: {bg_picker};
    color: {text_fg};
    display: none;
}}

InlinePicker.visible {{
    display: block;
}}

#streaming-bar {{
    width: 100%;
    height: 1;
    background: {bg_base};
    display: none;
}}

#streaming-bar.visible {{
    display: block;
}}

#composer-top-rule, #composer-bottom-rule {{
    width: 100%;
    height: 1;
    color: {border};
    background: {bg_base};
}}

#composer-top-rule.focused {{
    color: {border_focus};
}}

#composer-row {{
    width: 100%;
    height: auto;
    min-height: 1;
    max-height: 4;
    layout: horizontal;
    background: {bg_base};
}}

#composer-sigil {{
    width: 3;
    height: 1;
    color: {accent_bright};
    text-style: bold;
    background: {bg_base};
    padding: 0;
}}

ComposerWidget, ComposerWidget:focus {{
    width: 1fr;
    height: auto;
    min-height: 1;
    max-height: 4;
    border: none;
    padding: 0;
    background: {bg_base};
    color: {text_fg};
    scrollbar-background: {bg_base};
    scrollbar-background-hover: {bg_base};
    scrollbar-background-active: {bg_base};
    scrollbar-color: {border};
    scrollbar-color-hover: {accent_dim};
    scrollbar-color-active: {accent};
    scrollbar-size-vertical: 1;
}}

StatusBarWidget {{
    width: 100%;
    height: 1;
    background: {bg_base};
}}

.picker-row-selected {{
    background: {bg_select};
}}
"""
