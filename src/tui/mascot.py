"""Data-driven semantic Braille mascot loader and Rich Text renderer for SiopeChat v2."""

from __future__ import annotations

import importlib.resources as importlib_resources
import struct
import zlib
from dataclasses import dataclass
from functools import lru_cache

from rich.style import Style
from rich.text import Text

from .theme import RGB

_BRAILLE: tuple[str, ...] = (" ",) + tuple(chr(0x2800 + i) for i in range(1, 256))

_DEFAULT_PALETTE: dict[str, RGB] = {
    "primary": (168, 127, 245),
    "dim": (92, 66, 150),
    "white": (244, 240, 255),
    "gray": (152, 144, 174),
}

_BADGE_FRAMES: tuple[tuple[tuple[str, int], ...], ...] = (
    (("✦", 1), (" ", 0), ("⠋", 3), ("⣿", 1), ("⠂", 4)),
    (("✧", 2), (" ", 0), ("⠙", 3), ("⣷", 1), ("⠄", 4)),
    (("✦", 1), (" ", 0), ("⠹", 3), ("⣯", 1), ("⠆", 4)),
    (("✦", 3), (" ", 0), ("⠸", 1), ("⣟", 3), ("⠇", 2)),
    (("✧", 2), (" ", 0), ("⠼", 1), ("⡿", 1), ("⠋", 4)),
    (("✦", 1), (" ", 0), ("⠴", 3), ("⢿", 1), ("⠙", 4)),
    (("✦", 3), (" ", 0), ("⠦", 3), ("⣻", 1), ("⠈", 2)),
    (("✧", 2), (" ", 0), ("⠧", 1), ("⣽", 3), ("⠁", 4)),
)


@lru_cache(maxsize=16)
def _role_styles(primary: RGB, dim: RGB, white: RGB, gray: RGB) -> tuple[Style | None, ...]:
    return (None, *(Style(color=f"rgb({r},{g},{b})") for r, g, b in (primary, dim, white, gray)))


def _styles_for_palette(palette: dict[str, RGB]) -> tuple[Style | None, ...]:
    return _role_styles(
        palette.get("primary", _DEFAULT_PALETTE["primary"]),
        palette.get("dim", _DEFAULT_PALETTE["dim"]),
        palette.get("white", _DEFAULT_PALETTE["white"]),
        palette.get("gray", _DEFAULT_PALETTE["gray"]),
    )


@lru_cache(maxsize=128)
def _render_mascot_frame(
    size: str,
    idx: int,
    styles: tuple[Style | None, ...],
) -> tuple[Text, ...]:
    asset = load_mascot_asset()
    width, height, masks, roles = asset.sizes[size]
    frame_offset = idx * width * height
    lines: list[Text] = []

    for y in range(height):
        row_start = frame_offset + y * width
        row_masks = masks[row_start : row_start + width]
        row_roles = roles[row_start : row_start + width]
        line = Text()
        run_chars: list[str] = []
        prev_role = 0
        for mask, role in zip(row_masks, row_roles, strict=False):
            if role != prev_role and run_chars:
                line.append("".join(run_chars), style=styles[prev_role])
                run_chars.clear()
            prev_role = role
            run_chars.append(_BRAILLE[mask])
        if run_chars:
            line.append("".join(run_chars), style=styles[prev_role])
        lines.append(line)
    return tuple(lines)


@dataclass(frozen=True, slots=True)
class MascotAsset:
    """In-memory decoded mascot frames loaded once at startup from assets/mascot.bin."""

    frame_count: int
    fps: float
    sizes: dict[str, tuple[int, int, bytes, bytes]]


@lru_cache(maxsize=1)
def load_mascot_asset() -> MascotAsset:
    """Read and decompress the packaged mascot.bin file once per process."""
    blob = importlib_resources.files("tui.assets").joinpath("mascot.bin").read_bytes()
    magic, _version, num_sizes, frame_count = struct.unpack_from("<4sBBH", blob, 0)
    if magic != b"SMAS":
        raise ValueError("Invalid mascot.bin asset header")
    (fps,) = struct.unpack_from("<f", blob, 8)
    offset = 12
    sizes: dict[str, tuple[int, int, bytes, bytes]] = {}
    for _ in range(num_sizes):
        name_len, width, height = struct.unpack_from("<BHH", blob, offset)
        offset += 5
        name = blob[offset : offset + name_len].decode("utf-8")
        offset += name_len
        (packed_len,) = struct.unpack_from("<I", blob, offset)
        offset += 4
        raw = zlib.decompress(blob[offset : offset + packed_len])
        offset += packed_len
        half = len(raw) // 2
        sizes[name] = (width, height, raw[:half], raw[half:])
    return MascotAsset(frame_count=frame_count, fps=fps, sizes=sizes)


class MascotRenderer:
    """Renders preloaded semantic Braille mascot frames into Rich Text or compact badges."""

    def __init__(self) -> None:
        self._asset = load_mascot_asset()

    @property
    def frame_count(self) -> int:
        return self._asset.frame_count

    @property
    def fps(self) -> float:
        return self._asset.fps

    def size_for(self, cols: int, rows: int) -> str | None:
        """Select hero/compact preset for available pane dimensions, or None if cramped."""
        if cols >= 84 and rows >= 20:
            return "hero"
        if cols >= 56 and rows >= 13:
            return "compact"
        return None

    def dimensions(self, size: str) -> tuple[int, int]:
        """Return (width, height) in terminal cells."""
        width, height, _, _ = self._asset.sizes[size]
        return (width, height)

    def render_rich(
        self,
        frame_index: int,
        palette: dict[str, RGB],
        *,
        size: str = "hero",
    ) -> list[Text]:
        """Render one mascot frame as styled Rich Text lines."""
        idx = frame_index % self._asset.frame_count
        styles = _styles_for_palette(palette)
        return list(_render_mascot_frame(size, idx, styles))

    def mini_badge(self, frame_index: int, palette: dict[str, RGB]) -> Text:
        """Render a 1-line animated 5-cell Braille badge."""
        styles = _styles_for_palette(palette)
        cells = _BADGE_FRAMES[frame_index % len(_BADGE_FRAMES)]
        badge = Text()
        for ch, role in cells:
            badge.append(ch, style=styles[role])
        return badge
