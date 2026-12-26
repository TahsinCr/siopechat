"""Client-side zero-dependency update checker for `siopechat` and `siopechat-backend`.

The Rust daemon stays distribution-agnostic and offline; Python clients check PyPI
directly with a 24-hour local cache and reuse the daemon's `install_method` metadata.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from siopechat_backend import UpdateInfo

_CACHE_TTL_SECONDS = 24.0 * 3600.0
_TIMEOUT_SECONDS = 5.0
_CACHE_IO_LOCK = threading.Lock()
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+._]([0-9A-Za-z.-]+))?$")
_UPGRADE_COMMANDS: dict[str, str] = {
    "homebrew": "brew upgrade {pkg}",
    "uv_tool": "uv tool upgrade {pkg}",
    "pipx": "pipx upgrade {pkg}",
    "pip": "pip install --upgrade {pkg}",
    "aur": "yay -Syu {pkg}",
    "winget": "winget upgrade {pkg}",
}


def is_newer_version(latest: str | None, current: str | None) -> bool:
    """Return True if `latest` is strictly newer than `current` (major.minor.patch)."""
    if not latest or not current:
        return False
    m_lat = _SEMVER_RE.match(latest.strip())
    m_cur = _SEMVER_RE.match(current.strip())
    if not m_lat or not m_cur:
        return latest.strip() != current.strip()
    lat_core = tuple(int(m_lat.group(i)) for i in (1, 2, 3))
    cur_core = tuple(int(m_cur.group(i)) for i in (1, 2, 3))
    if lat_core != cur_core:
        return lat_core > cur_core
    # Release beats pre-release of the same core version.
    return m_lat.group(4) is None and m_cur.group(4) is not None


def _upgrade_command(install_method: str, package_name: str) -> str | None:
    tmpl = _UPGRADE_COMMANDS.get((install_method or "").lower())
    return tmpl.format(pkg=package_name) if tmpl else None


def _fetch_pypi_latest_sync(package_name: str) -> tuple[str, str | None]:
    url = f"https://pypi.org/pypi/{package_name}/json"
    req = urllib.request.Request(url, headers={"User-Agent": "siopechat-tui-updater/1"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    info = payload.get("info") if isinstance(payload, dict) else None
    version = str(info.get("version") or "").strip() if isinstance(info, dict) else ""
    if not version:
        raise ValueError("PyPI response missing info.version")
    rel_url = None
    if isinstance(info, dict):
        rel_url = info.get("release_url") or info.get("package_url") or info.get("project_url")
    return version, (str(rel_url) if rel_url else None)


def _read_cache_entry_sync(cache_path: Path, package_name: str) -> dict[str, Any] | None:
    with _CACHE_IO_LOCK, contextlib.suppress(OSError, ValueError):
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            entry = raw.get(package_name)
            if isinstance(entry, dict):
                return entry
    return None


def _update_cache_entry_sync(cache_path: Path, package_name: str, entry: dict[str, Any]) -> None:
    with _CACHE_IO_LOCK, contextlib.suppress(OSError):
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        existing[package_name] = entry
        payload = json.dumps(existing, indent=2).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(
            prefix=".update-check.", suffix=".tmp", dir=str(cache_path.parent)
        )
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp_name, cache_path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise


async def check_package_update(
    backend: Any,
    package_name: str,
    *,
    current_version: str,
    force: bool = False,
    cache_path: Path | None = None,
) -> UpdateInfo:
    """Check `package_name` for updates using daemon install metadata + client-side PyPI fetch."""
    install_method = "unknown"
    daemon_info: UpdateInfo | None = None
    with contextlib.suppress(Exception):
        daemon_info = await backend.updater.check_update(
            package_name, current_version=current_version, force=force
        )
    if daemon_info is not None:
        install_method = str(getattr(daemon_info, "install_method", None) or "unknown")
        # Respect live/mocked results when caller provides a real answer or explicit error.
        if (
            getattr(daemon_info, "update_available", False)
            or getattr(daemon_info, "latest_version", None) is not None
            or getattr(daemon_info, "error", None) is not None
        ):
            return daemon_info

    resolved_cache = cache_path
    if resolved_cache is None:
        cfg_dir = getattr(getattr(backend, "paths", None), "config_dir", None)
        if cfg_dir is not None:
            resolved_cache = Path(cfg_dir) / "update_check.json"

    now = time.time()
    entry = (
        await asyncio.to_thread(_read_cache_entry_sync, resolved_cache, package_name)
        if not force and resolved_cache is not None
        else None
    )
    if (
        not force
        and isinstance(entry, dict)
        and isinstance(entry.get("checked_at"), (int, float))
        and (now - float(entry["checked_at"])) < _CACHE_TTL_SECONDS
        and entry.get("latest_version")
    ):
        latest = str(entry["latest_version"])
        rel_url = entry.get("release_url")
        avail = is_newer_version(latest, current_version)
        return UpdateInfo(
            package_name=package_name,
            current_version=current_version,
            latest_version=latest,
            update_available=avail,
            install_method=install_method,
            upgrade_command=_upgrade_command(install_method, package_name) if avail else None,
            release_url=str(rel_url) if rel_url else None,
            error=None,
        )

    try:
        latest, rel_url = await asyncio.to_thread(_fetch_pypi_latest_sync, package_name)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return UpdateInfo(
            package_name=package_name,
            current_version=current_version,
            latest_version=None,
            update_available=False,
            install_method=install_method,
            upgrade_command=None,
            release_url=None,
            error=str(exc),
        )

    if resolved_cache is not None:
        await asyncio.to_thread(
            _update_cache_entry_sync,
            resolved_cache,
            package_name,
            {
                "checked_at": now,
                "latest_version": latest,
                "release_url": rel_url,
            },
        )

    avail = is_newer_version(latest, current_version)
    return UpdateInfo(
        package_name=package_name,
        current_version=current_version,
        latest_version=latest,
        update_available=avail,
        install_method=install_method,
        upgrade_command=_upgrade_command(install_method, package_name) if avail else None,
        release_url=rel_url,
        error=None,
    )
