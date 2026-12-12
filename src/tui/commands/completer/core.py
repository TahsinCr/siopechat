"""In-memory completion catalog cache, argument parsing context, and shared option helpers."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, is_dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from ...widgets.picker import PickerModel, PickerOption
from ..flags import parse_flags_for_command
from ..registry import COMMAND_BY_NAME, quote_backtick, split_command_args

if TYPE_CHECKING:
    from siopechat_backend import BrowserProfileInfo, SiopeBackend

    from ...app import SiopeApp


def _normalize_gemini_models(models: tuple[Any, ...] | list[Any]) -> tuple[Any, ...]:
    """Strip the leading '4 ' version prefix from Gemini model display titles."""
    out: list[Any] = []
    for m in models:
        mid = str(getattr(m, "id", ""))
        title = getattr(m, "title", None)
        if mid.startswith("gemini-") and isinstance(title, str) and title.startswith("4 "):
            new_title = title[2:]
            m = (
                replace(m, title=new_title)
                if is_dataclass(m)
                else SimpleNamespace(**{**vars(m), "title": new_title})
            )
        out.append(m)
    return tuple(out)


@dataclass(slots=True)
class CompletionCache:
    """In-memory catalog cache: accounts, models, projects, and chats persist until /sync or mutations."""

    ttl: float = 15.0
    _accounts: tuple[Any, ...] | None = None
    _models: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    _chats: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    _projects: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    _tags: tuple[float, tuple[Any, ...]] | None = None
    _downloads: tuple[float, tuple[Any, ...]] | None = None
    _browser_profiles: tuple[BrowserProfileInfo, ...] | None = None

    def _fresh(self, ts: float) -> bool:
        return (time.monotonic() - ts) < self.ttl

    def set_accounts(self, accounts: tuple[Any, ...] | list[Any]) -> None:
        self._accounts = tuple(accounts)

    def set_models(self, account_key: str, models: tuple[Any, ...] | list[Any]) -> None:
        self._models[account_key] = _normalize_gemini_models(models)

    def set_projects(self, account_key: str, projects: tuple[Any, ...] | list[Any]) -> None:
        self._projects[account_key] = tuple(projects)

    def set_chats(self, account_key: str, chats: tuple[Any, ...] | list[Any]) -> None:
        self._chats[account_key] = tuple(chats)

    def get_models_cached(self, account_key: str) -> tuple[Any, ...] | None:
        return self._models.get(account_key)

    def get_projects_cached(self, account_key: str) -> tuple[Any, ...] | None:
        return self._projects.get(account_key)

    def get_chats_cached(self, account_key: str) -> tuple[Any, ...] | None:
        return self._chats.get(account_key)

    def invalidate(self, *scopes: str) -> None:
        """Invalidate all or selected cache scopes after mutating commands."""
        if not scopes or "all" in scopes:
            self._accounts = None
            self._models.clear()
            self._chats.clear()
            self._projects.clear()
            self._tags = None
            self._downloads = None
            return
        for scope in scopes:
            if scope == "accounts":
                self._accounts = None
            elif scope == "models":
                self._models.clear()
            elif scope == "chats":
                self._chats.clear()
            elif scope == "projects":
                self._projects.clear()
            elif scope == "tags":
                self._tags = None
            elif scope == "downloads":
                self._downloads = None

    async def get_accounts(self, backend: Any, *, prefer_cache: bool = True) -> tuple[Any, ...]:
        if prefer_cache and self._accounts is not None:
            return self._accounts
        accs = tuple(await backend.accounts.list())
        self._accounts = accs
        return accs

    async def get_models(
        self, backend: Any, account_key: str, *, prefer_cache: bool = True
    ) -> tuple[Any, ...]:
        cached = self._models.get(account_key)
        if cached is not None:
            return cached
        if prefer_cache and self._models:
            return ()
        timeout_s = 2.5 if prefer_cache else 15.0
        try:
            models = _normalize_gemini_models(
                await asyncio.wait_for(backend.models.list(account_key), timeout=timeout_s)
            )
            if models:
                self._models[account_key] = models
            return models
        except Exception:
            return ()

    async def get_chats(
        self, backend: Any, account_key: str, *, limit: int = 5000, prefer_cache: bool = True
    ) -> tuple[Any, ...]:
        if limit <= 0:
            return ()
        cached = self._chats.get(account_key)
        if prefer_cache and cached is not None and (limit <= 5000 or len(cached) >= limit):
            return cached[:limit]
        try:
            page = await backend.chats.list(account_key, limit=max(5000, limit), sync=False)
            items = tuple(page.items)
            self._chats[account_key] = items
            return items[:limit]
        except Exception:
            return cached[:limit] if cached is not None else ()

    async def get_projects(
        self, backend: Any, account_key: str, *, prefer_cache: bool = True
    ) -> tuple[Any, ...]:
        cached = self._projects.get(account_key)
        if prefer_cache and cached is not None:
            return cached
        try:
            items = tuple(await backend.projects.list(account_key, sync=False))
            self._projects[account_key] = items
            return items
        except Exception:
            return cached if cached is not None else ()

    async def get_project_chats(
        self, backend: Any, account_key: str, project_id: str
    ) -> tuple[Any, ...]:
        chats = await self.get_chats(backend, account_key, limit=5000, prefer_cache=True)
        return tuple(c for c in chats if c.project_id == project_id)

    async def _ordered_enabled_account_keys(
        self, backend: Any, prefer_account: str | None = None
    ) -> list[str]:
        accounts = await self.get_accounts(backend, prefer_cache=True)
        keys = [a.key for a in accounts if a.enabled]
        if prefer_account and prefer_account in keys:
            keys.remove(prefer_account)
            keys.insert(0, prefer_account)
        elif prefer_account and not keys:
            keys = [prefer_account]
        return keys

    async def get_all_projects(
        self, backend: Any, *, prefer_account: str | None = None
    ) -> tuple[Any, ...]:
        keys = await self._ordered_enabled_account_keys(backend, prefer_account)
        if not keys:
            return ()
        groups = await asyncio.gather(*(self.get_projects(backend, k) for k in keys))
        return tuple(p for sub in groups for p in sub)

    async def get_all_chats(
        self,
        backend: Any,
        *,
        limit_per_account: int = 5000,
        prefer_account: str | None = None,
    ) -> tuple[Any, ...]:
        keys = await self._ordered_enabled_account_keys(backend, prefer_account)
        if not keys:
            return ()
        groups = await asyncio.gather(
            *(self.get_chats(backend, k, limit=limit_per_account) for k in keys)
        )
        items = [c for sub in groups for c in sub]
        items.sort(key=lambda c: getattr(c, "updated_at", 0.0) or 0.0, reverse=True)
        return tuple(items)

    async def get_tags(self, backend: Any) -> tuple[Any, ...]:
        if self._tags is not None and self._fresh(self._tags[0]):
            return self._tags[1]
        try:
            items = tuple(await backend.tags.list())
            self._tags = (time.monotonic(), items)
            return items
        except Exception:
            return ()

    async def get_downloads(self, backend: Any) -> tuple[Any, ...]:
        if self._downloads is not None and self._fresh(self._downloads[0]):
            return self._downloads[1]
        try:
            items = tuple(await backend.downloads.list_downloads())
            self._downloads = (time.monotonic(), items)
            return items
        except Exception:
            return ()

    async def get_browser_profiles(self, backend: SiopeBackend) -> tuple[BrowserProfileInfo, ...]:
        if self._browser_profiles is None:
            self._browser_profiles = await backend.accounts.get_cached_browser_profiles()
        return self._browser_profiles

    async def refresh_browser_profiles(
        self, backend: SiopeBackend
    ) -> tuple[BrowserProfileInfo, ...]:
        self._browser_profiles = await backend.accounts.sync_browser_profiles()
        return self._browser_profiles


@dataclass(frozen=True, slots=True)
class ArgCtx:
    """Normalized parsing context passed to per-command argument completers."""

    app: SiopeApp
    pane: Any
    cmd_name: str
    before: str
    arg_index: int
    q: str
    raw_q: str
    tokens: list[str]
    prefix_tokens: list[str]

    def payload(
        self,
        val: str,
        *,
        quote_if_spaces: bool = False,
        always_backtick: bool = False,
    ) -> str:
        formatted = (
            quote_backtick(val) if (always_backtick or (quote_if_spaces and " " in val)) else val
        )
        if self.prefix_tokens:
            pref = " ".join(
                quote_backtick(t) if (" " in t or always_backtick) else t
                for t in self.prefix_tokens
            )
            return f"/{self.cmd_name} {pref} {formatted}"
        return f"/{self.cmd_name} {formatted}"

    def prefix_only_payload(self) -> str:
        if self.prefix_tokens:
            pref = " ".join(quote_backtick(t) if " " in t else t for t in self.prefix_tokens)
            return f"/{self.cmd_name} {pref}"
        return f"/{self.cmd_name}"

    def make_picker(
        self, title: str, items: list[PickerOption], *, limit: int | None = 10
    ) -> PickerModel | None:
        if not items:
            return None
        return PickerModel(
            mode="ac_arg",
            title=title,
            items=items if limit is None else items[:limit],
            replace_span=(0, len(self.before)),
        )


ArgCompleter = Callable[[ArgCtx], Awaitable[PickerModel | None]]


def should_auto_execute_arg_payload(payload: str, *, opt_id: str = "") -> bool:
    """Return True when Enter on an `ac_arg` option has all required args and should run."""
    if opt_id == "__default_browser__":
        return True
    try:
        tokens = split_command_args(payload.lstrip("/"))
    except ValueError:
        return False
    if len(tokens) < 2:
        return False
    cmd = tokens[0].lower()
    args = tokens[1:]
    if cmd in {"attach", "project-attach", "account-add", "voice-file"} and payload.endswith("/"):
        return False
    args = parse_flags_for_command(cmd, args).positional
    cmd_def = COMMAND_BY_NAME.get(cmd)
    required = max(1, cmd_def.min_args) if cmd_def is not None else 1
    return len(args) >= required


async def eligible_models_for_pane(
    app: SiopeApp, pane: Any, *, prefer_cache: bool = False
) -> list[tuple[Any, Any]]:
    """Return `(AccountInfo, ModelInfo)` pairs allowed for `pane`."""
    accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=prefer_cache)
    if not accounts:
        return []
    if pane.messages:
        if pane.account_key:
            eligible_accs = [a for a in accounts if a.key == pane.account_key]
        elif pane.provider:
            eligible_accs = [a for a in accounts if a.provider == pane.provider and a.enabled]
        else:
            eligible_accs = []
    else:
        eligible_accs = [a for a in accounts if a.enabled]

    results = await asyncio.gather(
        *(
            app.completion_cache.get_models(app.backend, acc.key, prefer_cache=prefer_cache)
            for acc in eligible_accs
        )
    )
    return [(acc, m) for acc, models in zip(eligible_accs, results, strict=False) for m in models]


def path_completions(prefix_str: str) -> list[tuple[str, str]]:
    """Return local filesystem path suggestions for path-taking commands."""
    raw = prefix_str.strip()
    expanded = os.path.expanduser(raw) if raw else "."
    p = Path(expanded)
    if raw.endswith("/") or (p.exists() and p.is_dir() and not raw):
        base_dir = p
        name_prefix = ""
        display_dir = raw if raw.endswith("/") else ""
    else:
        base_dir = p.parent if str(p.parent) else Path(".")
        name_prefix = p.name.lower()
        parent_str = str(Path(raw).parent)
        display_dir = "" if parent_str in {"", "."} else (parent_str.rstrip("/") + "/")

    if not base_dir.exists() or not base_dir.is_dir():
        return []
    out: list[tuple[str, str]] = []
    try:
        entries = sorted(base_dir.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(".") and not name_prefix.startswith("."):
            continue
        if name_prefix and not entry.name.lower().startswith(name_prefix):
            continue
        suffix = "/" if entry.is_dir() else ""
        label = f"{display_dir}{entry.name}{suffix}"
        out.append((label, "directory" if entry.is_dir() else "file"))
        if len(out) >= 12:
            break
    return out


def split_arg_tail(arg_tail: str) -> tuple[list[str], bool]:
    """Split command arguments preserving backtick/quoted phrases, tracking trailing space cleanly."""
    try:
        tokens = split_command_args(arg_tail)
        trailing = arg_tail.endswith(" ")
        return tokens, trailing
    except ValueError:
        tokens = arg_tail.split()
        if tokens and tokens[-1].startswith(("`", '"', "'")):
            tokens[-1] = tokens[-1][1:]
        return tokens, False


def filter_candidates(
    ctx: ArgCtx,
    candidates: list[tuple[str, str, bool]],
    *,
    always_backtick: bool = False,
) -> list[PickerOption]:
    return [
        PickerOption(
            id=val,
            label=val,
            detail=desc,
            payload=ctx.payload(val, quote_if_spaces=quote_flag, always_backtick=always_backtick),
        )
        for val, desc, quote_flag in candidates
        if not ctx.q or ctx.q in val.lower()
    ]


def path_picker(ctx: ArgCtx, *, title: str) -> PickerModel | None:
    items = [
        PickerOption(
            id=val,
            label=val,
            detail=desc,
            payload=ctx.payload(val, quote_if_spaces=True),
        )
        for val, desc in path_completions(ctx.raw_q)
    ]
    return ctx.make_picker(title, items)
