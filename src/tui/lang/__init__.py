"""Localization bundles and English-command/localized-help catalog for SiopeChat v2."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

_LANG_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True, slots=True)
class CommandDoc:
    """Localized help metadata for an English slash action."""

    desc: str
    usage: tuple[str, ...] = ()
    args: str = ""


class LanguageBundle:
    """Merged UI and command-help bundle with English fallback."""

    def __init__(self, locale: str, data: dict[str, Any], fallback: dict[str, Any]) -> None:
        self.locale = locale
        self._ui: dict[str, str] = {
            **fallback.get("ui", {}),
            **data.get("ui", {}),
        }
        fb_cmds = fallback.get("commands", {})
        dt_cmds = data.get("commands", {})
        self._commands: dict[str, CommandDoc] = {}
        for name in set(fb_cmds) | set(dt_cmds):
            entry = {**fb_cmds.get(name, {}), **dt_cmds.get(name, {})}
            raw_usage = entry.get("usage") or ()
            if isinstance(raw_usage, str):
                usage_t = (raw_usage,)
            else:
                usage_t = tuple(str(u) for u in raw_usage)
            self._commands[name] = CommandDoc(
                desc=str(entry.get("desc", "")),
                usage=usage_t,
                args=str(entry.get("args", "")),
            )

    def t(self, msg_key: str, /, **fmt: Any) -> str:
        """Translate a UI key cleanly with optional format substitutions."""
        template = self._ui.get(msg_key, msg_key)
        if fmt:
            try:
                return template.format(**fmt)
            except Exception:
                return template
        return template

    def cmd(self, name: str) -> CommandDoc:
        """Fetch localized description, usage variants, and argument hint for `name`."""
        return self._commands.get(name, CommandDoc(desc=name))


def available_locales() -> tuple[str, ...]:
    """List bundled locale codes sorted alphabetically."""
    return tuple(sorted(p.stem for p in _LANG_DIR.glob("*.json")))


def load_language(locale: str) -> LanguageBundle:
    """Load `locale` merged over `en.json` fallback."""
    en_path = _LANG_DIR / "en.json"
    fallback = orjson.loads(en_path.read_bytes()) if en_path.exists() else {}
    norm = locale.strip().lower().split("-")[0] or "en"
    target_path = _LANG_DIR / f"{norm}.json"
    if target_path.exists() and target_path != en_path:
        data = json.loads(target_path.read_text(encoding="utf-8"))
    else:
        data = {}
    return LanguageBundle(norm, data, fallback)
