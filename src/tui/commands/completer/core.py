"""In-memory completion catalog cache, argument parsing context, and shared option helpers."""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, is_dataclass, replace
from heapq import nsmallest
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from ...widgets.picker import PickerModel, PickerOption
from ..flags import parse_flags_for_command
from ..registry import (
    COMMAND_BY_NAME,
    MULTI_DELETE_COMMANDS,
    quote_backtick,
    split_command_args,
)
from ..registry import (
    quote_double as quote_double,
)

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
    _all_chats_cache: dict[tuple[str | None, int], tuple[Any, ...]] = field(default_factory=dict)
    _all_projects_cache: dict[str | None, tuple[Any, ...]] = field(default_factory=dict)
    _project_chats_cache: dict[tuple[str, str], tuple[Any, ...]] = field(default_factory=dict)
    _ranked_models_cache: dict[
        tuple[str, bool, bool], tuple[tuple[int, int, int, int, int, Any], ...]
    ] = field(default_factory=dict)

    def _fresh(self, ts: float) -> bool:
        return (time.monotonic() - ts) < self.ttl

    def set_accounts(self, accounts: tuple[Any, ...] | list[Any]) -> None:
        self._accounts = tuple(accounts)
        self._all_chats_cache.clear()
        self._all_projects_cache.clear()

    def set_models(self, account_key: str, models: tuple[Any, ...] | list[Any]) -> None:
        self._models[account_key] = _normalize_gemini_models(models)
        self._drop_ranked_models(account_key)

    def set_projects(self, account_key: str, projects: tuple[Any, ...] | list[Any]) -> None:
        self._projects[account_key] = tuple(projects)
        self._all_projects_cache.clear()

    def set_chats(self, account_key: str, chats: tuple[Any, ...] | list[Any]) -> None:
        self._chats[account_key] = tuple(chats)
        self._all_chats_cache.clear()
        self._drop_project_chats(account_key)

    def _drop_ranked_models(self, account_key: str) -> None:
        for k in [k for k in self._ranked_models_cache if k[0] == account_key]:
            del self._ranked_models_cache[k]

    def _drop_project_chats(self, account_key: str) -> None:
        for k in [k for k in self._project_chats_cache if k[0] == account_key]:
            del self._project_chats_cache[k]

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
            self._all_chats_cache.clear()
            self._all_projects_cache.clear()
            self._project_chats_cache.clear()
            self._ranked_models_cache.clear()
            return
        for scope in scopes:
            if scope == "accounts":
                self._accounts = None
                self._all_chats_cache.clear()
                self._all_projects_cache.clear()
            elif scope == "models":
                self._models.clear()
                self._ranked_models_cache.clear()
            elif scope == "chats":
                self._chats.clear()
                self._all_chats_cache.clear()
                self._project_chats_cache.clear()
            elif scope == "projects":
                self._projects.clear()
                self._all_projects_cache.clear()
            elif scope == "tags":
                self._tags = None
            elif scope == "downloads":
                self._downloads = None

    async def get_accounts(self, backend: Any, *, prefer_cache: bool = True) -> tuple[Any, ...]:
        if prefer_cache and self._accounts is not None:
            return self._accounts
        accs = tuple(await backend.accounts.list())
        self._accounts = accs
        self._all_chats_cache.clear()
        self._all_projects_cache.clear()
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
                self._drop_ranked_models(account_key)
            return models
        except Exception:
            return ()

    def get_ranked_models(
        self,
        account_key: str,
        models: tuple[Any, ...],
        *,
        temporary: bool = False,
        project_only: bool = False,
    ) -> tuple[tuple[int, int, int, int, int, Any], ...]:
        """Return cached grouped+ranked model entries for `(account_key, temporary, project_only)`."""
        if not models:
            return ()
        cache_key = (account_key, temporary, project_only)
        if self._models.get(account_key) is models:
            cached = self._ranked_models_cache.get(cache_key)
            if cached is not None:
                return cached
        filtered = (
            tuple(
                m
                for m in models
                if (not temporary or getattr(m, "supports_temporary", True))
                and (not project_only or getattr(m, "supports_project_only", True))
            )
            if (temporary or project_only)
            else models
        )
        entries = _rank_models_entries(filtered)
        if self._models.get(account_key) is models:
            self._ranked_models_cache[cache_key] = entries
        return entries

    async def get_chats(
        self, backend: Any, account_key: str, *, limit: int = 5000, prefer_cache: bool = True
    ) -> tuple[Any, ...]:
        if limit <= 0:
            return ()
        cached = self._chats.get(account_key)
        if prefer_cache and cached is not None and (limit <= 5000 or len(cached) >= limit):
            return cached[:limit]
        try:
            page = await backend.chats.list(account_key, limit=max(5000, limit))
            items = tuple(page.items)
            self._chats[account_key] = items
            self._all_chats_cache.clear()
            self._drop_project_chats(account_key)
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
            self._all_projects_cache.clear()
            return items
        except Exception:
            return cached if cached is not None else ()

    async def get_project_chats(
        self, backend: Any, account_key: str, project_id: str
    ) -> tuple[Any, ...]:
        ckey = (account_key, project_id)
        if account_key in self._chats:
            cached = self._project_chats_cache.get(ckey)
            if cached is not None:
                return cached
        chats = await self.get_chats(backend, account_key, limit=5000, prefer_cache=True)
        res = tuple(c for c in chats if c.project_id == project_id)
        if account_key in self._chats:
            self._project_chats_cache[ckey] = res
        return res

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
        if self._accounts is not None:
            cached = self._all_projects_cache.get(prefer_account)
            if cached is not None:
                return cached
        keys = await self._ordered_enabled_account_keys(backend, prefer_account)
        if not keys:
            return ()
        if all(k in self._projects for k in keys):
            res = tuple(p for k in keys for p in self._projects[k])
        else:
            groups = await asyncio.gather(*(self.get_projects(backend, k) for k in keys))
            res = tuple(p for sub in groups for p in sub)
        if self._accounts is not None and all(k in self._projects for k in keys):
            self._all_projects_cache[prefer_account] = res
        return res

    async def get_all_chats(
        self,
        backend: Any,
        *,
        limit_per_account: int = 5000,
        prefer_account: str | None = None,
    ) -> tuple[Any, ...]:
        ckey = (prefer_account, limit_per_account)
        if self._accounts is not None:
            cached = self._all_chats_cache.get(ckey)
            if cached is not None:
                return cached
        keys = await self._ordered_enabled_account_keys(backend, prefer_account)
        if not keys:
            return ()
        if limit_per_account <= 5000 and all(k in self._chats for k in keys):
            items = [c for k in keys for c in self._chats[k][:limit_per_account]]
        else:
            groups = await asyncio.gather(
                *(self.get_chats(backend, k, limit=limit_per_account) for k in keys)
            )
            items = [c for sub in groups for c in sub]
        items.sort(key=lambda c: getattr(c, "updated_at", 0.0) or 0.0, reverse=True)
        res = tuple(items)
        if self._accounts is not None and all(k in self._chats for k in keys):
            self._all_chats_cache[ckey] = res
        return res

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
            items = tuple(await backend.downloads.list())
            self._downloads = (time.monotonic(), items)
            return items
        except Exception:
            return ()

    async def get_browser_profiles(self, backend: SiopeBackend) -> tuple[BrowserProfileInfo, ...]:
        if self._browser_profiles is None:
            self._browser_profiles = await backend.accounts.list_browser_profiles()
        return self._browser_profiles

    async def refresh_browser_profiles(
        self, backend: SiopeBackend
    ) -> tuple[BrowserProfileInfo, ...]:
        self._browser_profiles = await backend.accounts.list_browser_profiles()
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
    if cmd in MULTI_DELETE_COMMANDS:
        return False
    args = tokens[1:]
    if cmd in {"attach", "project-attach", "account-add", "voice-file"} and payload.endswith("/"):
        return False
    args = parse_flags_for_command(cmd, args).positional
    cmd_def = COMMAND_BY_NAME.get(cmd)
    required = max(1, cmd_def.min_args) if cmd_def is not None else 1
    return len(args) >= required


_GPT_MODEL_RE = re.compile(r"^gpt-(\d+)(?:[.-](\d{1,2}))?(?:-([a-z-]+?))?(?:-wm)?$")
_CLAUDE_MODEL_RE = re.compile(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8}.*)?$")
_CHATMODE_MAIN_ORDER: dict[str, tuple[int, str]] = {
    "default": (0, "Auto"),
    "instant": (1, "Instant"),
    "thinking": (2, "Thinking"),
}
_CHATMODE_MINI_ORDER: dict[str, tuple[int, str]] = {
    "mini": (0, "Instant"),
    "t-mini": (1, "Thinking"),
}


def _model_version_key(model_id: str) -> tuple[tuple[int, int] | None, str]:
    """Extract `(version_tuple, family)` from GPT or Claude model IDs."""
    low = model_id.lower()
    if m := _GPT_MODEL_RE.match(low):
        return (int(m.group(1)), int(m.group(2) or 0)), m.group(3) or "default"
    if m := _CLAUDE_MODEL_RE.match(low):
        return (int(m.group(2)), int(m.group(3) or 0)), m.group(1)
    return None, ""


def _fmt_ver(ver: tuple[int, int]) -> str:
    return f"{ver[0]}.{ver[1]}" if ver[1] else f"{ver[0]}"


def _effort_option_for_variant(
    model: Any,
    eff_id: str,
    eff_name: str,
    target_effort: str | None,
    order_key: tuple[int, int],
) -> tuple[tuple[int, int], Any]:
    return (
        order_key,
        SimpleNamespace(
            id=eff_id,
            name=eff_name,
            rank=0,
            target_model=str(model.id),
            target_effort=target_effort,
        ),
    )


def group_chatmode_models(models: tuple[Any, ...] | list[Any]) -> tuple[Any, ...]:
    """Collapse same-version chatmode GPT models into main and mini entries with ordered efforts."""
    buckets: dict[tuple[tuple[int, int], bool], list[tuple[str, Any]]] = {}
    passthrough: list[tuple[int, Any]] = []
    first_pos: dict[tuple[tuple[int, int], bool], int] = {}

    for idx, m in enumerate(models):
        mid = str(getattr(m, "id", ""))
        is_wm = bool(getattr(m, "work_mode", False))
        ver, fam = _model_version_key(mid)
        is_main = fam in _CHATMODE_MAIN_ORDER
        is_mini = fam in _CHATMODE_MINI_ORDER
        if (
            not is_wm
            and mid.lower().startswith("gpt-")
            and ver is not None
            and (is_main or is_mini)
            and (fam == "thinking" or not getattr(m, "efforts", ()))
        ):
            bkey = (ver, is_mini)
            buckets.setdefault(bkey, []).append((fam, m))
            first_pos.setdefault(bkey, idx)
        else:
            passthrough.append((idx, m))

    merged: list[tuple[int, Any]] = list(passthrough)
    for (ver, is_mini), items in buckets.items():
        if len(items) == 1:
            merged.append((first_pos[(ver, is_mini)], items[0][1]))
            continue
        order_map = _CHATMODE_MINI_ORDER if is_mini else _CHATMODE_MAIN_ORDER
        effort_entries: list[tuple[tuple[int, int], Any]] = []
        member_ids: set[str] = set()
        base_model: Any = None
        for fam, m in items:
            member_ids.add(str(m.id))
            base_order, base_label = order_map[fam]
            if fam in {"default", "mini"}:
                base_model = m
            if fam == "thinking":
                raw_effs = tuple(getattr(m, "efforts", ()) or ())
                if raw_effs:
                    for e_idx, e in enumerate(raw_effs):
                        eid = str(getattr(e, "id", e))
                        ename = str(getattr(e, "name", eid))
                        effort_entries.append(
                            _effort_option_for_variant(m, eid, ename, eid, (base_order, e_idx))
                        )
                    continue
            if is_mini:
                eff_id = "instant" if fam == "mini" else "thinking"
            else:
                eff_id = "auto" if fam == "default" else fam
            effort_entries.append(
                _effort_option_for_variant(m, eff_id, base_label, None, (base_order, 0))
            )

        effort_entries.sort(key=lambda pair: pair[0])
        efforts = tuple(
            SimpleNamespace(
                id=e.id,
                name=e.name,
                rank=rank,
                target_model=e.target_model,
                target_effort=e.target_effort,
            )
            for rank, (_, e) in enumerate(effort_entries)
        )
        rep = base_model or items[0][1]
        ver_slug = f"gpt-{ver[0]}" + (f"-{ver[1]}" if ver[1] else "")
        base_id = (
            str(base_model.id)
            if base_model is not None
            else (f"{ver_slug}-mini" if is_mini else ver_slug)
        )
        title = f"GPT-{_fmt_ver(ver)} Mini" if is_mini else f"GPT-{_fmt_ver(ver)}"
        merged.append(
            (
                first_pos[(ver, is_mini)],
                SimpleNamespace(
                    id=base_id,
                    title=title,
                    provider=getattr(rep, "provider", "chatgpt"),
                    efforts=efforts,
                    default_effort=efforts[0].id if efforts else None,
                    rank=int(getattr(rep, "rank", 0) or 0),
                    work_mode=False,
                    supports_temporary=all(
                        getattr(m, "supports_temporary", True) for _, m in items
                    ),
                    supports_project_only=all(
                        getattr(m, "supports_project_only", True) for _, m in items
                    ),
                    _member_ids=frozenset(member_ids),
                ),
            )
        )

    merged.sort(key=lambda pair: pair[0])
    return tuple(m for _, m in merged)


def resolve_model_effort(model: Any, effort_id: str | None) -> tuple[str, str | None]:
    """Resolve a (possibly grouped) model + effort into the real backend `(model_id, effort_id)`."""
    if effort_id is not None:
        q = effort_id.lower()
        for e in getattr(model, "efforts", ()) or ():
            eid = str(getattr(e, "id", ""))
            ename = str(getattr(e, "name", eid))
            if eid.lower() == q or ename.lower() == q:
                target_model = getattr(e, "target_model", None)
                if target_model is not None:
                    return str(target_model), getattr(e, "target_effort", None)
                return str(model.id), eid
    if getattr(model, "_member_ids", None) and getattr(model, "efforts", ()):
        first = model.efforts[0]
        return str(getattr(first, "target_model", model.id)), getattr(first, "target_effort", None)
    return str(model.id), effort_id


def find_model_entry(models: tuple[Any, ...] | list[Any], model_id: str | None) -> Any | None:
    """Find a model entry matching `model_id`, including grouped chatmode member IDs."""
    if not model_id:
        return None
    for m in models:
        if str(getattr(m, "id", "")) == model_id:
            return m
        members = getattr(m, "_member_ids", None)
        if members and model_id in members:
            return m
    return None


def active_effort_id(model: Any, pane_model: str | None, pane_effort: str | None) -> str | None:
    """Return the active effort ID on a (possibly grouped) model entry."""
    if not getattr(model, "_member_ids", None):
        return pane_effort
    for e in getattr(model, "efforts", ()) or ():
        if getattr(e, "target_model", None) == pane_model and (
            getattr(e, "target_effort", None) == pane_effort
        ):
            return str(e.id)
    return getattr(model, "default_effort", None)


def _rank_models_entries(
    models: tuple[Any, ...] | list[Any],
) -> tuple[tuple[int, int, int, int, int, Any], ...]:
    """Group chatmode variants and compute `(tier, mode_rank, -maj, -min, m_idx, model)` entries."""
    grouped = group_chatmode_models(models)
    max_by_group: dict[tuple[bool, str], tuple[int, int]] = {}
    max_chatmode: tuple[int, int] | None = None

    parsed: list[tuple[int, Any, bool, bool, tuple[int, int] | None, str]] = []
    for m_idx, m in enumerate(grouped):
        mid = str(getattr(m, "id", ""))
        is_wm = bool(getattr(m, "work_mode", False))
        is_chatmode_gpt = not is_wm and mid.lower().startswith("gpt-")
        ver, fam = _model_version_key(mid)
        parsed.append((m_idx, m, is_wm, is_chatmode_gpt, ver, fam))
        if ver is None:
            continue
        if is_chatmode_gpt:
            if max_chatmode is None or ver > max_chatmode:
                max_chatmode = ver
        else:
            gk = (is_wm, fam)
            prev = max_by_group.get(gk)
            if prev is None or ver > prev:
                max_by_group[gk] = ver

    ranked: list[tuple[int, int, int, int, int, Any]] = []
    for m_idx, m, is_wm, is_chatmode_gpt, ver, fam in parsed:
        if ver is None:
            ranked.append((0, 0, 0, 0, m_idx, m))
            continue
        if is_chatmode_gpt:
            is_latest = ver == max_chatmode
            mode_rank = 1
        else:
            is_latest = ver == max_by_group[(is_wm, fam)]
            mode_rank = 0
        tier = 0 if is_latest else 1
        ranked.append((tier, mode_rank, -ver[0], -ver[1], m_idx, m))
    ranked.sort(key=lambda item: item[:5])
    return tuple(ranked)


def sort_models_latest_first(models: tuple[Any, ...] | list[Any]) -> tuple[Any, ...]:
    """Group chatmode variants and sort models with latest versions before older ones."""
    if not models:
        return ()
    return tuple(entry[5] for entry in _rank_models_entries(models))


async def eligible_models_for_pane(
    app: SiopeApp, pane: Any, *, prefer_cache: bool = False
) -> list[tuple[Any, Any]]:
    """Return `(AccountInfo, ModelInfo)` pairs globally sorted in two tiers (latest, then older)."""
    cache = app.completion_cache
    accounts = await cache.get_accounts(app.backend, prefer_cache=prefer_cache)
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
    if not eligible_accs:
        return []

    is_temp = bool(getattr(pane, "temporary", False))
    is_project_only = False
    proj_id = getattr(pane, "project_id", None)
    if proj_id and pane.account_key:
        projects = await cache.get_projects(app.backend, pane.account_key, prefer_cache=True)
        proj = next((p for p in projects if p.id == proj_id), None)
        if proj is not None:
            is_project_only = bool(getattr(proj, "project_only", False)) or (
                getattr(proj, "memory_scope", None) in {"project_only", "project_v2"}
            )

    if prefer_cache and all(cache.get_models_cached(acc.key) is not None for acc in eligible_accs):
        results: Any = [cache.get_models_cached(acc.key) or () for acc in eligible_accs]
    else:
        results = await asyncio.gather(
            *(
                cache.get_models(app.backend, acc.key, prefer_cache=prefer_cache)
                for acc in eligible_accs
            )
        )

    if len(eligible_accs) == 1:
        acc = eligible_accs[0]
        entries = cache.get_ranked_models(
            acc.key, results[0], temporary=is_temp, project_only=is_project_only
        )
        return [(acc, entry[5]) for entry in entries]

    ranked_all: list[tuple[int, int, int, int, int, int, Any, Any]] = []
    for acc_idx, (acc, models) in enumerate(zip(eligible_accs, results, strict=False)):
        entries = cache.get_ranked_models(
            acc.key, models, temporary=is_temp, project_only=is_project_only
        )
        for tier, mode_rank, neg_v0, neg_v1, m_idx, m in entries:
            ranked_all.append((tier, acc_idx, mode_rank, neg_v0, neg_v1, m_idx, acc, m))
    ranked_all.sort(key=lambda item: item[:6])
    return [(acc, m) for _, _, _, _, _, _, acc, m in ranked_all]


def format_model_title(model: Any, *, has_work_mode: bool = False) -> str:
    """Append `(chatmode)` to non-work-mode models when an account mixes both modes."""
    title = str(getattr(model, "title", None) or model.id)
    if has_work_mode and not getattr(model, "work_mode", False) and "(chatmode)" not in title:
        return f"{title} (chatmode)"
    return title


def path_completions(prefix_str: str) -> list[tuple[str, str]]:
    """Return local filesystem path suggestions for path-taking commands."""
    raw = prefix_str.strip()
    expanded = os.path.expanduser(raw) if raw else "."
    p = Path(expanded)
    if not raw or raw.endswith(("/", os.sep)):
        base_dir = p
        name_prefix = ""
        display_dir = raw
    else:
        base_dir = p.parent
        name_prefix = p.name.lower()
        parent_str = str(Path(raw).parent)
        display_dir = "" if parent_str in {"", "."} else (parent_str.rstrip("/") + "/")

    try:
        with os.scandir(base_dir) as entries:
            show_hidden = name_prefix.startswith(".")
            matches = []
            for entry in entries:
                name = entry.name
                if name.startswith(".") and not show_hidden:
                    continue
                low = name.lower()
                if low.startswith(name_prefix):
                    matches.append((not entry.is_dir(), low, name))
            ranked = nsmallest(12, matches, key=lambda item: item[:2])
    except OSError:
        return []
    return [
        (display_dir + name, "file") if is_file else (f"{display_dir}{name}/", "directory")
        for is_file, _, name in ranked
    ]


def split_arg_tail(arg_tail: str) -> tuple[list[str], bool]:
    """Split command arguments preserving backtick/quoted phrases, tracking trailing space cleanly."""
    try:
        tokens = split_command_args(arg_tail)
        trailing = arg_tail.endswith(" ")
        return tokens, trailing
    except ValueError:
        tokens: list[str] = []
        buf: list[str] = []
        quote_char: str | None = None
        for ch in arg_tail:
            if quote_char is not None:
                if ch == quote_char:
                    quote_char = None
                else:
                    buf.append(ch)
                continue
            if ch.isspace():
                if buf:
                    tokens.append("".join(buf))
                    buf.clear()
                continue
            if ch in {"`", '"', "'"}:
                quote_char = ch
                continue
            buf.append(ch)
        if buf:
            tokens.append("".join(buf))
        return tokens, False


def filter_candidates(
    ctx: ArgCtx,
    candidates: list[tuple[str, str, bool]],
    *,
    always_backtick: bool = False,
    limit: int | None = None,
) -> list[PickerOption]:
    out: list[PickerOption] = []
    q = ctx.q
    for val, desc, quote_flag in candidates:
        if q and q not in val.lower():
            continue
        out.append(
            PickerOption(
                id=val,
                label=val,
                detail=desc,
                payload=ctx.payload(
                    val, quote_if_spaces=quote_flag, always_backtick=always_backtick
                ),
            )
        )
        if limit is not None and len(out) >= limit:
            break
    return out


async def path_picker(ctx: ArgCtx, *, title: str) -> PickerModel | None:
    items = [
        PickerOption(
            id=val,
            label=val,
            detail=desc,
            payload=ctx.payload(val, quote_if_spaces=True),
        )
        for val, desc in await asyncio.to_thread(path_completions, ctx.raw_q)
    ]
    return ctx.make_picker(title, items)
