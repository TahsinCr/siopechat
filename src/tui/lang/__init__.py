"""Localization bundles and dynamic lazy locale discovery for SiopeChat v2."""

from __future__ import annotations

import contextlib
import locale as _locale
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

_LANG_DIR = Path(__file__).resolve().parent
_KNOWN_LOCALE_LABELS: dict[str, str] = {
    "en": "English",
    "tr": "Türkçe",
    "ru": "Русский",
    "zh": "简体中文",
    "zh-tw": "繁體中文",
    "es": "Español",
    "de": "Deutsch",
    "fr": "Français",
    "pt": "Português",
    "ja": "日本語",
    "ko": "한국어",
    "it": "Italiano",
    "pl": "Polski",
    "uk": "Українська",
    "id": "Bahasa Indonesia",
    "nl": "Nederlands",
    "vi": "Tiếng Việt",
    "sv": "Svenska",
    "cs": "Čeština",
    "ro": "Română",
    "hu": "Magyar",
    "fi": "Suomi",
    "az": "Azərbaycanca",
    "tk": "Türkmençe",
}
_LANG_CACHE: dict[Path, tuple[int, dict[str, Any]]] = {}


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


def _is_safe_locale(code: str) -> bool:
    return bool(code) and "/" not in code and "\\" not in code and ".." not in code


def locale_label(locale: str) -> str:
    """Return display label for a locale code without reading JSON files."""
    norm = locale.strip().lower()
    return _KNOWN_LOCALE_LABELS.get(norm) or locale.upper()


def available_locales(*, extra_dirs: Sequence[Path] = ()) -> tuple[str, ...]:
    """List locale stems discovered across search dirs without reading JSON contents."""
    codes: set[str] = set()
    for directory in (*extra_dirs, _LANG_DIR):
        if not directory.is_dir():
            continue
        for entry in directory.glob("*.json"):
            if entry.is_file() and _is_safe_locale(entry.stem):
                codes.add(entry.stem)
    if not codes:
        return ("en",)
    ordered = sorted(codes)
    if "en" in ordered:
        ordered.remove("en")
        ordered.insert(0, "en")
    return tuple(ordered)


def _resolve_locale_path(locale: str, extra_dirs: Sequence[Path]) -> Path | None:
    if not _is_safe_locale(locale):
        return None
    filename = f"{locale}.json"
    for directory in (*extra_dirs, _LANG_DIR):
        candidate = directory / filename
        if candidate.is_file():
            return candidate
    return None


def _validate_locale_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Language pack root must be a JSON object")

    ui = raw.get("ui")
    if ui is not None:
        if not isinstance(ui, dict):
            raise ValueError("'ui' section must be an object")
        for key, value in ui.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError(f"UI entry {key!r} must map string to string")

    commands = raw.get("commands")
    if commands is not None:
        if not isinstance(commands, dict):
            raise ValueError("'commands' section must be an object")
        for cmd_name, cmd_doc in commands.items():
            if not isinstance(cmd_name, str) or not isinstance(cmd_doc, dict):
                raise ValueError(f"Command entry {cmd_name!r} must be an object")
            for str_field in ("desc", "args"):
                if str_field in cmd_doc and not isinstance(cmd_doc[str_field], str):
                    raise ValueError(f"Command '{cmd_name}.{str_field}' must be a string")
            if "usage" in cmd_doc:
                usage = cmd_doc["usage"]
                if not isinstance(usage, str) and not (
                    isinstance(usage, list) and all(isinstance(item, str) for item in usage)
                ):
                    raise ValueError(
                        f"Command '{cmd_name}.usage' must be a string or list of strings"
                    )
    return raw


def _read_locale_file(path: Path) -> dict[str, Any]:
    mtime_ns = path.stat().st_mtime_ns
    cached = _LANG_CACHE.get(path)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    raw = orjson.loads(path.read_bytes())
    validated = _validate_locale_payload(raw)
    _LANG_CACHE[path] = (mtime_ns, validated)
    return validated


def load_language_checked(
    locale: str, *, extra_dirs: Sequence[Path] = ()
) -> tuple[LanguageBundle, str | None]:
    """Lazily load and validate `locale.json` merged over `en.json`, returning `(bundle, error)`."""
    fallback: dict[str, Any] = {}
    en_path = _resolve_locale_path("en", extra_dirs)
    en_error: str | None = None
    if en_path is not None:
        try:
            fallback = _read_locale_file(en_path)
        except Exception as exc:
            en_error = str(exc)

    raw_norm = locale.strip().lower() or "en"
    if not _is_safe_locale(raw_norm):
        return LanguageBundle("en", {}, fallback), f"Invalid locale name: {locale!r}"

    if raw_norm == "en":
        return LanguageBundle("en", {}, fallback), en_error

    if _resolve_locale_path(raw_norm, extra_dirs) is not None:
        norm = raw_norm
    else:
        hyphenated = raw_norm.replace("_", "-")
        if _resolve_locale_path(hyphenated, extra_dirs) is not None:
            norm = hyphenated
        else:
            norm = hyphenated.split("-")[0] or "en"

    if norm == "en":
        return LanguageBundle("en", {}, fallback), en_error

    target_path = _resolve_locale_path(norm, extra_dirs)
    if target_path is None:
        return LanguageBundle("en", {}, fallback), f"Language file not found: {norm}.json"

    try:
        data = _read_locale_file(target_path)
    except Exception as exc:
        return LanguageBundle("en", {}, fallback), str(exc)
    return LanguageBundle(norm, data, fallback), None


def _extract_lang_code(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = raw.strip().split(".")[0].split("@")[0]
    upper = cleaned.upper()
    if upper in {"C", "POSIX", ""}:
        return ""
    lowered = cleaned.lower().replace("_", "-")
    if lowered in {
        "zh-tw",
        "zh-hk",
        "zh-mo",
        "zh-hant",
        "zh-hant-tw",
        "zh-hant-hk",
        "zh-hant-mo",
        "chinese-taiwan",
        "chinese-hong kong",
        "chinese (traditional)",
    }:
        return "zh-tw"
    primary = lowered.split("-")[0]
    return {
        "turkish": "tr",
        "russian": "ru",
        "english": "en",
        "chinese": "zh",
        "spanish": "es",
        "german": "de",
        "french": "fr",
        "portuguese": "pt",
        "japanese": "ja",
        "korean": "ko",
        "italian": "it",
        "polish": "pl",
        "ukrainian": "uk",
        "indonesian": "id",
        "dutch": "nl",
        "vietnamese": "vi",
        "swedish": "sv",
        "czech": "cs",
        "romanian": "ro",
        "hungarian": "hu",
        "finnish": "fi",
        "azerbaijani": "az",
        "turkmen": "tk",
    }.get(primary, primary)


def detect_system_locale(
    *,
    available: Sequence[str] = ("en", "tr", "ru"),
    platform: str | None = None,
) -> str:
    """Detect the OS language across Linux, macOS, and Windows, falling back to `'en'`."""
    avail_set = {code.lower() for code in available}
    plat = platform if platform is not None else sys.platform
    candidates: list[str] = []

    for env_var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = os.environ.get(env_var, "")
        if env_var == "LANGUAGE" and val:
            candidates.extend(val.split(":"))
        elif val:
            candidates.append(val)

    if plat == "win32":
        with contextlib.suppress(Exception):
            import ctypes

            lcid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())  # type: ignore[attr-defined]
            win_loc = _locale.windows_locale.get(lcid)
            if win_loc:
                candidates.append(win_loc)

    with contextlib.suppress(Exception):
        loc_lang, _ = _locale.getlocale()
        if loc_lang:
            candidates.append(loc_lang)

    if plat == "darwin" and not any(_extract_lang_code(c) for c in candidates):
        with contextlib.suppress(Exception):
            proc = subprocess.run(
                ["defaults", "read", "-g", "AppleLocale"],
                capture_output=True,
                text=True,
                timeout=0.5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                candidates.append(proc.stdout.strip())

    for cand in candidates:
        code = _extract_lang_code(cand)
        if not code:
            continue
        if code in avail_set:
            return code
        if "-" in code:
            base = code.split("-")[0]
            if base in avail_set:
                return base
    return "en"


def load_language(locale: str, *, extra_dirs: Sequence[Path] = ()) -> LanguageBundle:
    """Load `locale` merged over `en.json` fallback."""
    return load_language_checked(locale, extra_dirs=extra_dirs)[0]
