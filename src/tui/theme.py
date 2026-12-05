"""Theme system, provider badges, sparklines, and Textual CSS generation for SiopeChat v2."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import orjson
from rich.style import Style

RGB = tuple[int, int, int]

_SPARK_BLOCKS = "▁▂▃▄▅▆▇█"
_THEMES_DIR = Path(__file__).resolve().parent / "themes"
_KNOWN_THEME_LABELS: dict[str, str] = {
    "amethyst": "Amethyst (Eflatun Native)",
    "amethyst-obsidian": "Amethyst Obsidian (Deep Purple)",
    "amethyst-clear": "Amethyst Clear (Transparent)",
    "original": "Original (SiopeChat Mint)",
    "neon": "Neon (Electric Mint)",
    "cyber": "Cyber (Electric Blue)",
    "sunset": "Sunset (Rose Plum)",
    "serika": "Serika Dark (TapType Amber)",
    "amber": "Amber (Yellow-Orange Native)",
}
_COLOR_FIELDS = (
    "bg_base",
    "bg_user",
    "bg_code",
    "bg_picker",
    "bg_select",
    "border",
    "border_focus",
    "text",
    "text_dim",
    "text_muted",
    "accent",
    "accent_bright",
    "accent_dim",
    "ok",
    "warn",
    "err",
    "tag",
    "link",
)
_CORE_JSON_KEYS = frozenset({"schema_version", "name", "label", "colors", "mascot"})


def hex_to_rgb(value: str) -> RGB:
    """Parse a `#rrggbb` or `#rgb` hex color string into an `(r, g, b)` tuple."""
    if not isinstance(value, str):
        raise ValueError(f"Expected hex color string, got {type(value).__name__}")
    raw = value.strip()
    if not raw.startswith("#"):
        raise ValueError(f"Invalid hex color (missing '#'): {value!r}")
    digits = raw[1:]
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    if len(digits) != 6:
        raise ValueError(f"Invalid hex color length: {value!r}")
    try:
        return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))
    except ValueError as exc:
        raise ValueError(f"Invalid hex digits in color: {value!r}") from exc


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
    extra: dict[str, Any] = field(default_factory=dict)


_AMETHYST_MASCOT: dict[str, RGB] = {
    "primary": (215, 135, 255),
    "dim": (135, 95, 175),
    "white": (238, 238, 238),
    "gray": (158, 158, 158),
}

_FALLBACK_THEME = Theme(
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
    mascot=dict(_AMETHYST_MASCOT),
)

DEFAULT_THEME: str = "amethyst"

PROVIDERS: dict[str, tuple[str, RGB]] = {
    "chatgpt": ("◎", (116, 170, 156)),
    "gemini": ("✦", (138, 180, 248)),
    "claude": ("✳", (224, 160, 128)),
    "grok": ("𝕏", (196, 181, 253)),
}

_THEME_CACHE: dict[Path, tuple[int, Theme]] = {}
_LOADED_THEME_LABELS: dict[str, str] = {}


def _is_safe_pack_name(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name


def _resolve_theme_path(name: str, extra_dirs: Sequence[Path]) -> Path | None:
    if not _is_safe_pack_name(name):
        return None
    filename = f"{name}.json"
    for directory in (*extra_dirs, _THEMES_DIR):
        candidate = directory / filename
        if candidate.is_file():
            return candidate
    return None


def available_theme_names(*, extra_dirs: Sequence[Path] = ()) -> tuple[str, ...]:
    """Discover available theme stems across search dirs without reading JSON contents."""
    names: set[str] = set()
    for directory in (*extra_dirs, _THEMES_DIR):
        if not directory.is_dir():
            continue
        for entry in directory.glob("*.json"):
            if entry.is_file() and _is_safe_pack_name(entry.stem):
                names.add(entry.stem)
    if not names:
        return (DEFAULT_THEME,)
    ordered = sorted(names)
    if DEFAULT_THEME in ordered:
        ordered.remove(DEFAULT_THEME)
        ordered.insert(0, DEFAULT_THEME)
    return tuple(ordered)


def theme_label(name: str) -> str:
    """Return display label for a theme without eagerly reading its JSON file."""
    return (
        _LOADED_THEME_LABELS.get(name)
        or _KNOWN_THEME_LABELS.get(name)
        or name.replace("-", " ").title()
    )


def _parse_theme_payload(raw: Any, requested_name: str, base: Theme) -> Theme:
    if not isinstance(raw, dict):
        raise ValueError("Theme JSON root must be an object")

    schema_version = raw.get("schema_version", 1)
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValueError("'schema_version' must be an integer")

    raw_label = raw.get("label")
    if raw_label is not None and not isinstance(raw_label, str):
        raise ValueError("'label' must be a string")
    label = (
        raw_label.strip()
        if isinstance(raw_label, str) and raw_label.strip()
        else theme_label(requested_name)
    )

    colors_raw = raw.get("colors", {})
    if not isinstance(colors_raw, dict):
        raise ValueError("'colors' must be an object")

    parsed_colors: dict[str, RGB | None] = {}
    for field_name in _COLOR_FIELDS:
        if field_name not in colors_raw:
            parsed_colors[field_name] = getattr(base, field_name)
            continue
        val = colors_raw[field_name]
        if field_name == "bg_base" and val is None:
            parsed_colors[field_name] = None
        else:
            parsed_colors[field_name] = hex_to_rgb(val)

    mascot_raw = raw.get("mascot", {})
    if not isinstance(mascot_raw, dict):
        raise ValueError("'mascot' must be an object")
    parsed_mascot = dict(base.mascot)
    for key, val in mascot_raw.items():
        if not isinstance(key, str):
            raise ValueError("Mascot color keys must be strings")
        parsed_mascot[key] = hex_to_rgb(val)

    extra_sections = {k: v for k, v in raw.items() if k not in _CORE_JSON_KEYS}
    extra_colors = {k: v for k, v in colors_raw.items() if k not in _COLOR_FIELDS}
    if extra_colors:
        extra_sections["extra_colors"] = extra_colors

    return Theme(
        name=requested_name,
        label=label,
        bg_base=parsed_colors["bg_base"],
        bg_user=parsed_colors["bg_user"],  # type: ignore[arg-type]
        bg_code=parsed_colors["bg_code"],  # type: ignore[arg-type]
        bg_picker=parsed_colors["bg_picker"],  # type: ignore[arg-type]
        bg_select=parsed_colors["bg_select"],  # type: ignore[arg-type]
        border=parsed_colors["border"],  # type: ignore[arg-type]
        border_focus=parsed_colors["border_focus"],  # type: ignore[arg-type]
        text=parsed_colors["text"],  # type: ignore[arg-type]
        text_dim=parsed_colors["text_dim"],  # type: ignore[arg-type]
        text_muted=parsed_colors["text_muted"],  # type: ignore[arg-type]
        accent=parsed_colors["accent"],  # type: ignore[arg-type]
        accent_bright=parsed_colors["accent_bright"],  # type: ignore[arg-type]
        accent_dim=parsed_colors["accent_dim"],  # type: ignore[arg-type]
        ok=parsed_colors["ok"],  # type: ignore[arg-type]
        warn=parsed_colors["warn"],  # type: ignore[arg-type]
        err=parsed_colors["err"],  # type: ignore[arg-type]
        tag=parsed_colors["tag"],  # type: ignore[arg-type]
        link=parsed_colors["link"],  # type: ignore[arg-type]
        mascot=parsed_mascot,
        extra=extra_sections,
    )


def _load_theme_file(path: Path, requested_name: str, base: Theme) -> Theme:
    mtime_ns = path.stat().st_mtime_ns
    cached = _THEME_CACHE.get(path)
    if cached is not None and cached[0] == mtime_ns and cached[1].name == requested_name:
        return cached[1]
    raw = orjson.loads(path.read_bytes())
    theme = _parse_theme_payload(raw, requested_name, base)
    _THEME_CACHE[path] = (mtime_ns, theme)
    _LOADED_THEME_LABELS[theme.name] = theme.label
    return theme


def load_theme(name: str | None, *, extra_dirs: Sequence[Path] = ()) -> tuple[Theme, str | None]:
    """Lazily load and validate `name.json`, falling back safely on missing keys or errors."""
    norm = (name or DEFAULT_THEME).strip() or DEFAULT_THEME
    if not _is_safe_pack_name(norm):
        return _FALLBACK_THEME, f"Invalid theme name: {norm!r}"

    base_theme = _FALLBACK_THEME
    default_path = _resolve_theme_path(DEFAULT_THEME, extra_dirs)
    default_err: str | None = None
    if default_path is not None:
        try:
            base_theme = _load_theme_file(default_path, DEFAULT_THEME, _FALLBACK_THEME)
        except Exception as exc:
            default_err = str(exc)

    if norm == DEFAULT_THEME:
        return base_theme, default_err

    target_path = _resolve_theme_path(norm, extra_dirs)
    if target_path is None:
        return base_theme, f"Theme file not found: {norm}.json"

    try:
        return _load_theme_file(target_path, norm, base_theme), None
    except Exception as exc:
        return base_theme, str(exc)


def get_theme(name: str | None, *, extra_dirs: Sequence[Path] = ()) -> Theme:
    """Resolve a named theme or fall back cleanly to DEFAULT_THEME."""
    return load_theme(name, extra_dirs=extra_dirs)[0]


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
