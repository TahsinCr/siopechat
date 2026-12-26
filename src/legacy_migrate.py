"""One-way, isolated startup migration from legacy `config.json` extras into `tui-config.json`.

Only `bootstrap.py` calls `migrate_tui_config_once(config_dir)`. Nothing else depends on this file.
Fast-path returns immediately when `tui-config.json` already exists.
"""

from __future__ import annotations

from pathlib import Path

import orjson

from tui.tui_config import TuiConfig, TuiConfigStore

_TUI_EXTRA_KEYS = (
    "theme",
    "language_initialized",
    "date_time_format",
    "last_seen_version",
    "show_thinking",
    "shortcuts",
    "voice_account_key",
    "voice_language",
)


def migrate_tui_config_once(config_dir: Path) -> bool:
    """Copy TUI-only keys from legacy `config.json` into `tui-config.json` once.

    Returns True when migration ran and created `tui-config.json`, False on fast-path.
    """
    store = TuiConfigStore(config_dir)
    if store.path.is_file():
        return False

    legacy_path = config_dir / "config.json"
    if not legacy_path.is_file():
        return False

    try:
        raw = orjson.loads(legacy_path.read_bytes())
    except Exception:
        return False
    if not isinstance(raw, dict):
        return False

    extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}
    migrated: dict[str, object] = {}
    if isinstance(raw.get("language"), str) and raw["language"]:
        migrated["language"] = raw["language"]
    for key in _TUI_EXTRA_KEYS:
        if key in extra:
            migrated[key] = extra[key]
        elif key in raw:
            migrated[key] = raw[key]

    if not migrated:
        return False

    store.save(TuiConfig.from_dict(migrated))
    return True
