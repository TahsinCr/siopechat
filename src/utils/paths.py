"""Resolve standard user storage paths with independent portable overrides."""

import os
from pathlib import Path

from platformdirs import PlatformDirs

_APP_DIRS = PlatformDirs("siopechat", appauthor=False)
_PORTABLE_VALUES = {"1", "true", "yes", "on"}


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _root(root: Path | None) -> Path:
    return Path(root).expanduser().resolve() if root is not None else project_root()


def portable_mode() -> bool:
    return os.environ.get("SIOPECHAT_PORTABLE", "").strip().casefold() in _PORTABLE_VALUES


def _path(
    variable: str, root: Path | None, portable_name: str, standard_dir: str, *parts: str
) -> Path:
    if value := os.environ.get(variable):
        path = Path(value).expanduser()
        return (path if path.is_absolute() else _root(root) / path).resolve()
    if root is not None or portable_mode():
        return _root(root) / portable_name
    return getattr(_APP_DIRS, standard_dir).joinpath(*parts)


def config_path(root: Path | None = None) -> Path:
    return _path("SIOPECHAT_CONFIG_PATH", root, "config.json", "user_config_path", "config.json")


def data_dir(root: Path | None = None) -> Path:
    return _path("SIOPECHAT_DATA_DIR", root, "data", "user_data_path")


def state_dir(root: Path | None = None) -> Path:
    return _path("SIOPECHAT_STATE_DIR", root, "data", "user_state_path")


def downloads_dir(root: Path | None = None) -> Path:
    return _path("SIOPECHAT_DOWNLOADS_DIR", root, "downloads", "user_downloads_path")


def cache_dir(root: Path | None = None) -> Path:
    return _path("SIOPECHAT_CACHE_DIR", root, ".cache", "user_cache_path")


def runtime_dir(root: Path | None = None) -> Path:
    return _path("SIOPECHAT_RUNTIME_DIR", root, ".runtime", "user_runtime_path")


def ensure_private_dir(path: Path) -> Path:
    path = Path(path)
    created = not path.exists()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if created and os.name != "nt":
        path.chmod(0o700)
    return path


def ensure_runtime_dir(path: Path | None = None) -> Path:
    path = Path(path) if path is not None else runtime_dir()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)
    return path
