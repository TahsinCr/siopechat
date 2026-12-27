"""Client-side zero-dependency update checker for `siopechat` and `siopechat-backend`.

The Rust daemon stays distribution-agnostic and offline; Python clients check PyPI
directly with a 24-hour local cache and reuse the daemon's `install_method` metadata.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import sys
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
_MSI_DOWNLOAD_TIMEOUT_SECONDS = 180.0
_MSI_MAX_BYTES = 250 * 1024 * 1024
_GITHUB_RELEASE_API_TMPL = (
    "https://api.github.com/repos/TahsinCr/siopechat/releases/tags/v{version}"
)
_CACHE_IO_LOCK = threading.Lock()
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+._]([0-9A-Za-z.-]+))?$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_UPGRADE_COMMANDS: dict[str, str] = {
    "homebrew": "brew upgrade {pkg}",
    "uv_tool": "uv tool upgrade {pkg}",
    "pipx": "pipx upgrade {pkg}",
    "pip": "pip install --upgrade {pkg}",
    "aur": "yay -Syu {pkg}",
    "winget": "winget upgrade {pkg}",
}

_MSI_APPLY_PS1 = r"""$ErrorActionPreference = 'Stop'
$updatesDir = Join-Path $env:LOCALAPPDATA 'SiopeChat\updates'
$pendingPath = Join-Path $updatesDir 'pending.json'
if (-not (Test-Path -LiteralPath $pendingPath)) { exit 0 }

$logPath = Join-Path $updatesDir 'msi-update.log'
$msiPath = $null
try {
    $pending = Get-Content -LiteralPath $pendingPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $version = [string]$pending.version
    $msiPath = [string]$pending.msi_path
    $expectedSha = ([string]$pending.sha256).ToLowerInvariant()
    $installDir = [string]$pending.install_dir

    if (-not $msiPath -or -not (Test-Path -LiteralPath $msiPath)) {
        throw 'Staged installer file is missing.'
    }
    if (-not $expectedSha -or $expectedSha.Length -ne 64) {
        throw 'Missing or invalid SHA256 checksum.'
    }

    Write-Host "[SiopeChat] Installing update v$version..."
    $actualSha = (Get-FileHash -LiteralPath $msiPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualSha -ne $expectedSha) {
        throw "SHA256 mismatch (expected $expectedSha, got $actualSha)."
    }

    if ($installDir) {
        $normRoot = [IO.Path]::GetFullPath($installDir).TrimEnd('\') + '\'
        $procs = Get-Process -Name 'siopechat-daemon' -ErrorAction SilentlyContinue | Where-Object {
            try {
                $_.Path -and $_.Path.StartsWith($normRoot, [System.StringComparison]::OrdinalIgnoreCase)
            } catch {
                $false
            }
        }
        if ($procs) {
            Write-Host '[SiopeChat] Stopping background daemon...'
            $procs | Stop-Process -ErrorAction SilentlyContinue
            $deadline = (Get-Date).AddSeconds(5)
            while ((Get-Date) -lt $deadline) {
                $alive = $procs | Where-Object { -not $_.HasExited }
                if (-not $alive) { break }
                Start-Sleep -Milliseconds 150
            }
            $alive = $procs | Where-Object { -not $_.HasExited }
            if ($alive) {
                $alive | Stop-Process -Force -ErrorAction SilentlyContinue
                Start-Sleep -Milliseconds 300
            }
        }
    }

    Write-Host '[SiopeChat] Applying update silently...'
    $args = @('/i', "`"$msiPath`"", '/qn', '/norestart', '/l*v', "`"$logPath`"")
    $proc = Start-Process -FilePath 'msiexec.exe' -ArgumentList $args -Wait -PassThru -NoNewWindow
    $rc = $proc.ExitCode
    if ($rc -ne 0 -and $rc -ne 3010) {
        throw "Windows Installer exited with code $rc. Log: $logPath"
    }
    Write-Host "[SiopeChat] Update v$version installed. Starting SiopeChat..."
} catch {
    Write-Host "[SiopeChat] Update failed: $($_.Exception.Message)" -ForegroundColor Red
} finally {
    Remove-Item -LiteralPath $pendingPath -Force -ErrorAction SilentlyContinue
    if ($msiPath -and (Test-Path -LiteralPath $msiPath)) {
        Remove-Item -LiteralPath $msiPath -Force -ErrorAction SilentlyContinue
    }
}
"""


def is_msi_install(install_method: str | None = None) -> bool:
    """Return True when running from the per-user Windows MSI installer."""
    if (install_method or "").strip().lower() == "msi":
        return True
    return os.environ.get("SIOPECHAT_INSTALL_METHOD", "").strip().lower() == "msi"


def default_msi_updates_dir() -> Path:
    """Return `%LOCALAPPDATA%\\SiopeChat\\updates` (outside the MSI install folder)."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "SiopeChat" / "updates"
    return Path.home() / "AppData" / "Local" / "SiopeChat" / "updates"


def _infer_msi_install_dir() -> str:
    """Infer `<install_root>` from `<install_root>\\runtime\\python.exe`."""
    exe = Path(sys.executable)
    if exe.parent.name.lower() == "runtime":
        return str(exe.parent.parent)
    return str(exe.parent)


def _fetch_msi_asset_info(version: str) -> tuple[str, str, str]:
    """Return `(filename, download_url, sha256_hex)` for the release Windows x64 MSI."""
    clean_ver = version.strip().lstrip("v")
    if not _SEMVER_RE.match(clean_ver):
        raise ValueError(f"Invalid release version: {version}")
    expected_name = f"siopechat-{clean_ver}-win-x64.msi"
    api_url = _GITHUB_RELEASE_API_TMPL.format(version=clean_ver)
    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "siopechat-tui-updater/1",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    assets = payload.get("assets") if isinstance(payload, dict) else None
    if not isinstance(assets, list):
        raise ValueError("GitHub release metadata missing assets list")
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        if str(asset.get("name") or "") != expected_name:
            continue
        url = str(asset.get("browser_download_url") or "").strip()
        if not url.startswith("https://github.com/TahsinCr/siopechat/releases/download/"):
            raise ValueError(f"Unexpected MSI download URL: {url}")
        digest = str(asset.get("digest") or "").strip().lower()
        if not digest.startswith("sha256:"):
            raise ValueError(f"Release asset {expected_name} is missing a SHA256 digest")
        sha_hex = digest.split(":", 1)[1].strip()
        if not _SHA256_RE.match(sha_hex):
            raise ValueError(f"Release asset {expected_name} has an invalid SHA256 digest")
        return expected_name, url, sha_hex
    raise ValueError(f"Windows MSI asset not found for release v{clean_ver}")


def stage_msi_update_sync(
    version: str,
    *,
    updates_dir: Path | None = None,
    install_dir: str | None = None,
    asset_info: tuple[str, str, str] | None = None,
) -> Path:
    """Download, SHA256-verify, and stage the Windows MSI to install on next launch."""
    clean_ver = version.strip().lstrip("v")
    filename, download_url, expected_sha = asset_info or _fetch_msi_asset_info(clean_ver)
    target_dir = updates_dir or default_msi_updates_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    final_msi = target_dir / filename
    fd, tmp_name = tempfile.mkstemp(prefix=".siopechat-msi.", suffix=".tmp", dir=str(target_dir))
    hasher = hashlib.sha256()
    total = 0
    try:
        req = urllib.request.Request(
            download_url, headers={"User-Agent": "siopechat-tui-updater/1"}
        )
        with urllib.request.urlopen(req, timeout=_MSI_DOWNLOAD_TIMEOUT_SECONDS) as resp:
            if not resp.geturl().startswith("https://"):
                raise ValueError("Refusing non-HTTPS MSI download redirect")
            with os.fdopen(fd, "wb") as fh:
                while chunk := resp.read(65536):
                    total += len(chunk)
                    if total > _MSI_MAX_BYTES:
                        raise ValueError("MSI download exceeded maximum allowed size")
                    hasher.update(chunk)
                    fh.write(chunk)
        actual_sha = hasher.hexdigest().lower()
        if actual_sha != expected_sha.lower():
            raise ValueError(f"MSI SHA256 mismatch (expected {expected_sha}, got {actual_sha})")
        os.replace(tmp_name, final_msi)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise

    apply_script = target_dir / "apply_update.ps1"
    apply_script.write_text(_MSI_APPLY_PS1, encoding="utf-8")

    pending_payload = json.dumps(
        {
            "version": clean_ver,
            "msi_path": str(final_msi),
            "sha256": expected_sha.lower(),
            "install_dir": install_dir or _infer_msi_install_dir(),
        },
        indent=2,
    ).encode("utf-8")
    pending_path = target_dir / "pending.json"
    p_fd, p_tmp = tempfile.mkstemp(prefix=".pending.", suffix=".tmp", dir=str(target_dir))
    try:
        with os.fdopen(p_fd, "wb") as fh:
            fh.write(pending_payload)
        os.replace(p_tmp, pending_path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(p_tmp)
        raise
    return final_msi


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
    install_method = "msi" if is_msi_install() else "unknown"
    daemon_info: UpdateInfo | None = None
    with contextlib.suppress(Exception):
        daemon_info = await backend.updater.check_update(
            package_name, current_version=current_version, force=force
        )
    if daemon_info is not None:
        raw_method = str(getattr(daemon_info, "install_method", None) or "unknown")
        install_method = "msi" if is_msi_install(raw_method) else raw_method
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
