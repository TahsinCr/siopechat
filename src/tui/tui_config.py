"""Client-local TUI configuration store (`~/.siopechat/config/tui-config.json`)."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

DEFAULT_DATE_TIME_FORMAT = "auto"
DEFAULT_LANGUAGE_SETTING = "auto"


@dataclass(slots=True)
class TuiConfig:
    """UI-only settings kept separate from shared `siopechat-daemon` `config.json`."""

    theme: str = "amethyst"
    language: str = DEFAULT_LANGUAGE_SETTING
    language_initialized: bool = False
    date_time_format: str = DEFAULT_DATE_TIME_FORMAT
    show_thinking: bool = False
    shortcuts: dict[str, str] = field(default_factory=dict)
    voice_account_key: str | None = None
    voice_language: str | None = None
    last_seen_version: str = ""
    daemon_autostart_prompted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme": self.theme,
            "language": self.language,
            "language_initialized": self.language_initialized,
            "date_time_format": self.date_time_format,
            "show_thinking": self.show_thinking,
            "shortcuts": dict(self.shortcuts),
            "voice_account_key": self.voice_account_key,
            "voice_language": self.voice_language,
            "last_seen_version": self.last_seen_version,
            "daemon_autostart_prompted": self.daemon_autostart_prompted,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TuiConfig:
        shortcuts_raw = raw.get("shortcuts")
        shortcuts = (
            {str(k): str(v) for k, v in shortcuts_raw.items()}
            if isinstance(shortcuts_raw, dict)
            else {}
        )
        return cls(
            theme=str(raw.get("theme") or "amethyst"),
            language=str(raw.get("language") or DEFAULT_LANGUAGE_SETTING),
            language_initialized=bool(raw.get("language_initialized", False)),
            date_time_format=str(raw.get("date_time_format") or DEFAULT_DATE_TIME_FORMAT),
            show_thinking=bool(raw.get("show_thinking", False)),
            shortcuts=shortcuts,
            voice_account_key=raw.get("voice_account_key")
            if isinstance(raw.get("voice_account_key"), str)
            else None,
            voice_language=raw.get("voice_language")
            if isinstance(raw.get("voice_language"), str)
            else None,
            last_seen_version=str(raw.get("last_seen_version") or ""),
            daemon_autostart_prompted=bool(raw.get("daemon_autostart_prompted", False)),
        )


class TuiConfigStore:
    """Atomic `orjson` persistence for `tui-config.json`."""

    def __init__(self, config_dir: Path) -> None:
        self.path = config_dir / "tui-config.json"

    def load(self) -> TuiConfig:
        if not self.path.is_file():
            return TuiConfig()
        try:
            raw = orjson.loads(self.path.read_bytes())
        except Exception:
            return TuiConfig()
        if not isinstance(raw, dict):
            return TuiConfig()
        return TuiConfig.from_dict(raw)

    def save(self, cfg: TuiConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = orjson.dumps(cfg.to_dict(), option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tui-config.", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            if os.name == "posix":
                os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
