"""Locale-aware date/time formatting helpers for `/date-time [format]`."""

from __future__ import annotations

import locale
import math
from datetime import datetime, timezone

DATE_TIME_FORMATS: tuple[str, ...] = ("auto", "24h", "12h", "iso", "dmy", "mdy")

_FORMAT_PATTERNS: dict[str, str] = {
    "24h": "%Y-%m-%d %H:%M",
    "12h": "%Y-%m-%d %I:%M %p",
    "iso": "%Y-%m-%dT%H:%M:%SZ",
    "dmy": "%d.%m.%Y %H:%M",
    "mdy": "%m/%d/%Y %I:%M %p",
}

_DMY_LOCALE_PREFIXES: tuple[str, ...] = (
    "tr",
    "de",
    "ru",
    "fr",
    "es",
    "it",
    "pl",
    "uk",
    "cs",
    "ro",
    "hu",
    "fi",
)


def resolve_system_date_time_format() -> str:
    """Resolve `auto` to a concrete format key based on OS locale."""
    try:
        loc = (locale.getlocale()[0] or "").lower()
    except Exception:
        loc = ""
    if loc.startswith(("en_us", "en-us")):
        return "mdy"
    if loc.startswith(_DMY_LOCALE_PREFIXES):
        return "dmy"
    return "24h"


def resolve_format_key(fmt: str | None) -> str:
    if fmt in _FORMAT_PATTERNS:
        return fmt
    clean = (fmt or "auto").strip().lower()
    if clean == "auto" or clean not in _FORMAT_PATTERNS:
        return resolve_system_date_time_format()
    return clean


def format_timestamp(ts_unix: float | None, fmt: str = "auto") -> str:
    """Format a Unix timestamp (seconds) according to the active `/date-time` setting."""
    if ts_unix is None or not math.isfinite(ts_unix) or ts_unix <= 0:
        return "—"
    key = resolve_format_key(fmt)
    try:
        if key == "iso":
            dt = datetime.fromtimestamp(ts_unix, tz=timezone.utc)
            return dt.strftime(_FORMAT_PATTERNS["iso"])
        dt = datetime.fromtimestamp(ts_unix).astimezone()
        return dt.strftime(_FORMAT_PATTERNS[key])
    except (OverflowError, OSError, ValueError):
        return "—"
