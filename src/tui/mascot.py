"""Data-driven semantic Braille mascot loader and Rich Text renderer for SiopeChat v2."""

from __future__ import annotations

import importlib.resources as importlib_resources
import struct
import zlib
from dataclasses import dataclass
from functools import lru_cache

from rich.style import Style
from rich.text import Span, Text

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


@lru_cache(maxsize=32)
def _role_styles(primary: RGB, dim: RGB, white: RGB, gray: RGB) -> tuple[Style | None, ...]:
    return (None, *(Style(color=f"rgb({r},{g},{b})") for r, g, b in (primary, dim, white, gray)))


def _styles_for_palette(palette: dict[str, RGB]) -> tuple[Style | None, ...]:
    return _role_styles(
        palette.get("primary", _DEFAULT_PALETTE["primary"]),
        palette.get("dim", _DEFAULT_PALETTE["dim"]),
        palette.get("white", _DEFAULT_PALETTE["white"]),
        palette.get("gray", _DEFAULT_PALETTE["gray"]),
    )


@lru_cache(maxsize=256)
def _render_mascot_frame(
    size: str,
    idx: int,
    styles: tuple[Style | None, ...],
) -> tuple[Text, ...]:
    asset = load_mascot_asset()
    width, height, masks, roles = asset.sizes[size]
    braille = _BRAILLE
    n_styles = len(styles)
    frame_offset = idx * width * height
    masks_mv = memoryview(masks)
    roles_mv = memoryview(roles)
    lines: list[Text] = []

    for y in range(height):
        row_start = frame_offset + y * width
        row_end = row_start + width
        row_masks = masks_mv[row_start:row_end]
        row_roles = roles_mv[row_start:row_end]
        chars = [braille[m] for m in row_masks]
        spans: list[Span] = []
        run_start = 0
        prev_role = row_roles[0] if width else 0
        for col in range(1, width):
            role = row_roles[col]
            if role != prev_role:
                st = styles[prev_role] if prev_role < n_styles else None
                if st is not None:
                    spans.append(Span(run_start, col, st))
                run_start = col
                prev_role = role
        if width:
            st = styles[prev_role] if prev_role < n_styles else None
            if st is not None:
                spans.append(Span(run_start, width, st))
        lines.append(Text("".join(chars), spans=spans))
    return tuple(lines)


@lru_cache(maxsize=128)
def _render_mini_badge(idx: int, styles: tuple[Style | None, ...]) -> Text:
    cells = _BADGE_FRAMES[idx]
    plain = "".join(ch for ch, _ in cells)
    spans = [
        Span(pos, pos + len(ch), styles[role])
        for pos, (ch, role) in enumerate(cells)
        if role < len(styles) and styles[role] is not None
    ]
    return Text(plain, spans=spans)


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
    if frame_count <= 0:
        raise ValueError("Invalid mascot.bin frame count")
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
        return _render_mini_badge(frame_index % len(_BADGE_FRAMES), styles).copy()
