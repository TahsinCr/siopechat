"""Cache-backed live `/command` and `@tag` inline completion builders."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..shortcuts import EXTRA_BINDABLE_ACTIONS
from ..theme import THEMES
from ..widgets.picker import PickerModel, PickerOption
from .registry import (
    COMMAND_BY_NAME,
    available_commands,
    match_commands,
    quote_backtick,
    split_command_args,
)
from .tags import BUILTIN_ROOT_TAGS, active_at_query, format_tag_value

if TYPE_CHECKING:
    from ..app import SiopeApp

_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("chatgpt", "OpenAI ChatGPT"),
    ("gemini", "Google Gemini"),
    ("claude", "Anthropic Claude"),
    ("grok", "xAI Grok"),
)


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
    _browser_profiles: tuple[Any, ...] | None = None

    def _fresh(self, ts: float) -> bool:
        return (time.monotonic() - ts) < self.ttl

    def set_accounts(self, accounts: tuple[Any, ...] | list[Any]) -> None:
        self._accounts = tuple(accounts)

    def set_models(self, account_key: str, models: tuple[Any, ...] | list[Any]) -> None:
        self._models[account_key] = tuple(models)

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
        timeout_s = 2.5 if prefer_cache else 6.0
        try:
            models = tuple(
                await asyncio.wait_for(backend.models.list(account_key), timeout=timeout_s)
            )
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
            # The short chat picker and full completion list share one local snapshot.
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

    async def get_browser_profiles(self, backend: Any) -> tuple[Any, ...]:
        if self._browser_profiles is None:
            try:
                self._browser_profiles = tuple(
                    await asyncio.to_thread(backend.accounts.list_browser_profiles)
                )
            except Exception:
                self._browser_profiles = ()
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
        if always_backtick or (quote_if_spaces and " " in val):
            formatted = quote_backtick(val)
        else:
            formatted = val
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


def should_auto_execute_arg_payload(payload: str, *, opt_id: str = "") -> bool:
    """Return True when Enter on an `ac_arg` option has all required args and should run.

    Optional arguments (like `[browser]` in `/account-add`/`/account-update` or `[effort]` in
    `/model`) never block Enter execution; Tab/Space lets users fill them.
    """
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
    if cmd in {"attach", "project-attach", "account-cookies"} and payload.endswith("/"):
        return False
    cmd_def = COMMAND_BY_NAME.get(cmd)
    required = max(1, cmd_def.min_args) if cmd_def is not None else 1
    return len(args) >= required


async def eligible_models_for_pane(
    app: SiopeApp, pane: Any, *, prefer_cache: bool = False
) -> list[tuple[Any, Any]]:
    """Return `(AccountInfo, ModelInfo)` pairs allowed for `pane`.

    On an empty/new chat (no messages yet), all enabled accounts' models are shown.
    Once a chat has messages, restrict to the active account/provider of that conversation.
    """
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


def _path_completions(prefix_str: str) -> list[tuple[str, str]]:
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


def _split_arg_tail(arg_tail: str) -> tuple[list[str], bool]:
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


def _filter_candidates(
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


def _provider_options(ctx: ArgCtx) -> list[PickerOption]:
    return [
        PickerOption(
            id=p,
            label=p,
            detail=desc,
            provider=p,
            payload=ctx.payload(p),
        )
        for p, desc in _PROVIDERS
        if not ctx.q or p.startswith(ctx.q) or ctx.q in desc.lower()
    ]


async def _browser_options(ctx: ArgCtx) -> list[PickerOption]:
    profiles = await ctx.app.completion_cache.get_browser_profiles(ctx.app.backend)
    discovered = [bp.family for bp in profiles if getattr(bp, "family", None)]
    opts: list[PickerOption] = []
    if not ctx.q or "default".startswith(ctx.q):
        opts.append(
            PickerOption(
                id="__default_browser__",
                label="(default browser)",
                detail="auto-detect system browser",
                payload=ctx.prefix_only_payload(),
            )
        )
    seen: set[str] = set()
    for b in [*discovered, "chrome", "chromium", "brave", "edge", "firefox"]:
        if b not in seen and (not ctx.q or ctx.q in b.lower()):
            seen.add(b)
            opts.append(PickerOption(id=b, label=b, detail="browser", payload=ctx.payload(b)))
    return opts[:10]


async def _complete_account_name(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index == 0:
        accs = await ctx.app.completion_cache.get_accounts(ctx.app.backend)
        items = [
            PickerOption(
                id=a.key,
                label=a.key,
                detail=f"{a.label or a.provider} · {'enabled' if a.enabled else 'disabled'}",
                provider=a.provider,
                active=(a.key == ctx.pane.account_key),
                payload=ctx.payload(a.key),
            )
            for a in accs
            if not ctx.q or ctx.q in a.key.lower() or ctx.q in (a.label or "").lower()
        ]
        return ctx.make_picker(f"/{ctx.cmd_name} account", items)
    if ctx.cmd_name == "account-update" and ctx.arg_index == 1:
        return ctx.make_picker("/account-update browser (optional)", await _browser_options(ctx))
    return None


async def _complete_account_add_or_cookies(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index == 1:
        return ctx.make_picker(f"/{ctx.cmd_name} provider", _provider_options(ctx))
    if ctx.arg_index == 2:
        if ctx.cmd_name == "account-cookies":
            return _path_picker(ctx, title="/account-cookies file")
        return ctx.make_picker("/account-add browser (optional)", await _browser_options(ctx))
    return None


async def _complete_auth(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    return ctx.make_picker("/auth provider (optional)", _provider_options(ctx))


async def _complete_model(ctx: ArgCtx) -> PickerModel | None:
    pairs = await eligible_models_for_pane(ctx.app, ctx.pane, prefer_cache=True)
    if not pairs:
        return None
    multi_acc = len({a.key for a, _ in pairs}) > 1
    if ctx.arg_index == 0:
        items = [
            PickerOption(
                id=f"{acc.key}:{m.id}",
                label=m.id,
                detail=f"{m.title} · {acc.label or acc.provider}" if multi_acc else m.title,
                provider=m.provider,
                active=(acc.key == ctx.pane.account_key and m.id == ctx.pane.model),
                payload=f"/model {m.id}",
            )
            for acc, m in pairs
            if not ctx.q
            or ctx.q in m.id.lower()
            or ctx.q in m.title.lower()
            or ctx.q in acc.provider.lower()
            or ctx.q in (acc.label or "").lower()
        ]
        return ctx.make_picker("/model options", items, limit=None)
    if ctx.arg_index == 1 and ctx.tokens:
        sel_q = ctx.tokens[0].lower()
        matched_pair = next(
            (
                (a, m)
                for a, m in pairs
                if a.key == ctx.pane.account_key
                and (m.id.lower() == sel_q or m.title.lower() == sel_q)
            ),
            None,
        ) or next(
            ((a, m) for a, m in pairs if m.id.lower() == sel_q or m.title.lower() == sel_q),
            None,
        )
        if matched_pair is None or not matched_pair[1].efforts:
            return None
        target_m = matched_pair[1]
        items = [
            PickerOption(
                id=e.id,
                label=e.id,
                detail=f"{e.name} (default)" if e.id == target_m.default_effort else e.name,
                active=(e.id == (target_m.default_effort or ctx.pane.effort)),
                payload=f"/model {target_m.id} {e.id}",
            )
            for e in target_m.efforts
            if not ctx.q or ctx.q in e.id.lower() or ctx.q in e.name.lower()
        ]
        return ctx.make_picker(f"/model {target_m.id} [effort]", items, limit=None)
    return None


async def _complete_effort(ctx: ArgCtx) -> PickerModel | None:
    if not ctx.pane.account_key or ctx.arg_index != 0:
        return None
    models = await ctx.app.completion_cache.get_models(
        ctx.app.backend, ctx.pane.account_key, prefer_cache=True
    )
    current = next((m for m in models if m.id == ctx.pane.model), models[0] if models else None)
    if current is None or not current.efforts:
        return None
    items = [
        PickerOption(
            id=e.id,
            label=e.id,
            detail=e.name,
            active=(e.id == ctx.pane.effort),
            payload=ctx.payload(e.id),
        )
        for e in current.efforts
        if not ctx.q or ctx.q in e.id.lower() or ctx.q in e.name.lower()
    ]
    return ctx.make_picker(f"/effort ({current.id})", items)


def _path_picker(ctx: ArgCtx, *, title: str) -> PickerModel | None:
    paths = _path_completions(ctx.raw_q)
    items = [
        PickerOption(
            id=val,
            label=val,
            detail=desc,
            payload=ctx.payload(val, quote_if_spaces=True),
        )
        for val, desc in paths
    ]
    return ctx.make_picker(title, items)


async def _complete_theme(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    items = [
        PickerOption(
            id=name,
            label=name,
            detail=t.label,
            active=(name == ctx.app.app_theme.name),
            payload=ctx.payload(name),
        )
        for name, t in THEMES.items()
        if not ctx.q or ctx.q in name.lower() or ctx.q in t.label.lower()
    ]
    return ctx.make_picker("/theme options", items)


async def _complete_lang(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    items = [
        PickerOption(
            id=c,
            label=c,
            detail=n,
            active=(c == ctx.app.lang.locale),
            payload=ctx.payload(c),
        )
        for c, n in (("en", "English"), ("tr", "Türkçe"), ("ru", "Русский"))
        if not ctx.q or c.startswith(ctx.q) or ctx.q in n.lower()
    ]
    return ctx.make_picker("/lang options", items)


async def _complete_project_cmd(ctx: ArgCtx) -> PickerModel | None:
    if ctx.cmd_name == "chat-move":
        if not ctx.pane.account_key:
            return None
        projects = await ctx.app.completion_cache.get_projects(
            ctx.app.backend, ctx.pane.account_key
        )
    else:
        projects = await ctx.app.completion_cache.get_all_projects(
            ctx.app.backend, prefer_account=ctx.pane.account_key
        )
    if not projects:
        return None
    multi_acc = len({p.account_key for p in projects}) > 1
    if ctx.arg_index == 0:
        cands = [
            (p.name, f"{p.account_key} · {p.id}" if multi_acc else p.id, True) for p in projects
        ]
        return ctx.make_picker(
            f"/{ctx.cmd_name} options",
            _filter_candidates(ctx, cands, always_backtick=True),
            limit=None,
        )
    if ctx.cmd_name == "project-attach" and ctx.arg_index == 1:
        return _path_picker(ctx, title="/project-attach file path")
    if ctx.cmd_name == "project-detach" and ctx.arg_index == 1 and ctx.tokens:
        proj_q = ctx.tokens[0].lower()
        proj = next(
            (p for p in projects if p.id == ctx.tokens[0] or p.name.lower() == proj_q), None
        )
        if proj is None:
            return None
        try:
            atts = await ctx.app.backend.projects.list_attachments(proj.id)
        except Exception:
            atts = ()
        cands = [(a.name, a.id, True) for a in atts]
        return ctx.make_picker(
            f"/project-detach ({proj.name})",
            _filter_candidates(ctx, cands, always_backtick=True),
        )
    return None


async def _complete_attach(ctx: ArgCtx) -> PickerModel | None:
    return _path_picker(ctx, title="/attach path") if ctx.arg_index == 0 else None


async def _complete_attach_remove(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    cands = [(p.name, str(p), False) for p in ctx.pane.pending_attachments]
    return ctx.make_picker("/attach-remove options", _filter_candidates(ctx, cands))


async def _complete_attach_download(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    seen: set[str] = set()
    cands: list[tuple[str, str, bool]] = []
    for msg in reversed(ctx.pane.messages):
        for att in msg.attachments:
            if att.name not in seen:
                seen.add(att.name)
                cands.append((att.name, att.mime_type, True))
    if ctx.pane.chat_id:
        try:
            for uatt in await ctx.app.backend.downloads.list_chat_attachments(ctx.pane.chat_id):
                if uatt.name not in seen:
                    seen.add(uatt.name)
                    cands.append((uatt.name, uatt.mime_type, True))
        except Exception:
            pass
    return ctx.make_picker("/attach-download options", _filter_candidates(ctx, cands))


async def _complete_artifact(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    seen: set[str] = set()
    cands: list[tuple[str, str, bool]] = []
    for msg in reversed(ctx.pane.messages):
        for art in msg.artifacts:
            if art.name not in seen:
                seen.add(art.name)
                cands.append((art.name, art.mime_type, False))
    return ctx.make_picker(f"/{ctx.cmd_name} options", _filter_candidates(ctx, cands))


async def _complete_chat_open(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    chats = await ctx.app.completion_cache.get_all_chats(
        ctx.app.backend, limit_per_account=5000, prefer_account=ctx.pane.account_key
    )
    projs = await ctx.app.completion_cache.get_all_projects(
        ctx.app.backend, prefer_account=ctx.pane.account_key
    )
    accounts = await ctx.app.completion_cache.get_accounts(ctx.app.backend, prefer_cache=True)
    acc_labels = {a.key: (a.label or a.provider) for a in accounts}
    multi_acc = len([a for a in accounts if a.enabled]) > 1
    proj_names = {p.id: p.name for p in projs}
    items: list[PickerOption] = []
    for ch in chats:
        p_name = proj_names.get(ch.project_id, "") if ch.project_id else ""
        acc_label = acc_labels.get(ch.account_key, ch.account_key)
        if (
            ctx.q
            and ctx.q not in ch.title.lower()
            and ctx.q not in p_name.lower()
            and ctx.q not in acc_label.lower()
        ):
            continue
        if p_name:
            detail = f"◇ {p_name} · {acc_label}" if multi_acc else f"◇ {p_name}"
        else:
            detail = f"{acc_label} · {ch.id}" if multi_acc else ch.id
        items.append(
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=detail,
                active=(ch.id == ctx.pane.chat_id),
                payload=ctx.payload(ch.title, always_backtick=True),
            )
        )
    return ctx.make_picker("/chat-open options", items, limit=None)


async def _complete_project_chat_open(ctx: ArgCtx) -> PickerModel | None:
    projs = await ctx.app.completion_cache.get_all_projects(
        ctx.app.backend, prefer_account=ctx.pane.account_key
    )
    multi_acc = len({p.account_key for p in projs}) > 1
    if ctx.arg_index == 0:
        items = [
            PickerOption(
                id=p.id,
                label=p.name,
                detail=f"{p.account_key} · {p.id}" if multi_acc else p.id,
                payload=ctx.payload(p.name, always_backtick=True),
            )
            for p in projs
            if not ctx.q
            or ctx.q in p.name.lower()
            or ctx.q in p.id.lower()
            or ctx.q in p.account_key.lower()
        ]
        return ctx.make_picker("/project-chat-open [project]", items, limit=None)
    if ctx.prefix_tokens:
        proj_target = ctx.prefix_tokens[0]
        proj = next(
            (p for p in projs if p.id == proj_target or p.name.lower() == proj_target.lower()),
            None,
        )
        if proj is None:
            return None
        proj_chats = await ctx.app.completion_cache.get_project_chats(
            ctx.app.backend, proj.account_key, proj.id
        )
        items = [
            PickerOption(
                id=ch.id,
                label=ch.title,
                detail=f"{proj.account_key} · {ch.id}" if multi_acc else ch.id,
                active=(ch.id == ctx.pane.chat_id),
                payload=ctx.payload(ch.title, always_backtick=True),
            )
            for ch in proj_chats
            if not ctx.q or ctx.q in ch.title.lower() or ctx.q in ch.id.lower()
        ]
        return ctx.make_picker(f"/project-chat-open ({proj.name})", items, limit=None)
    return None


async def _complete_download_remove(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    dls = await ctx.app.completion_cache.get_downloads(ctx.app.backend)
    items = [
        PickerOption(
            id=d.id,
            label=d.name,
            detail=f"{d.id} · {d.size_bytes} B",
            payload=ctx.payload(d.id),
        )
        for d in dls
        if not ctx.q or ctx.q in d.id.lower() or ctx.q in d.name.lower()
    ]
    return ctx.make_picker("/download-remove options", items)


async def _complete_help(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    caps = ctx.app.capabilities_for(ctx.pane.account_key)
    cands = [(c.name, ctx.app.lang.cmd(c.name).desc, False) for c in available_commands(caps)]
    return ctx.make_picker("/help options", _filter_candidates(ctx, cands))


async def _complete_search(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index < 1:
        return None
    cands = [
        ("all", "Search everything", False),
        ("chats", "Chat titles", False),
        ("messages", "Message bodies", False),
        ("artifacts", "AI artifacts", False),
        ("sources", "Web sources", False),
    ]
    return ctx.make_picker("/search scope", _filter_candidates(ctx, cands))


async def _complete_select(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    cands = [
        (str(idx), " ".join((u_msg.text if u_msg else "").split())[:48] or f"Turn #{idx}", False)
        for idx, (u_msg, _ais) in enumerate(ctx.pane.turns())
    ]
    return ctx.make_picker("/select turn", _filter_candidates(ctx, cands))


async def _complete_pane_focus(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    cands = [(str(i), f"Pane #{i}", False) for i in range(1, len(ctx.app.workspace.pane_ids()) + 1)]
    return ctx.make_picker("/pane-focus options", _filter_candidates(ctx, cands))


async def _complete_shortcut_edit(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index == 0:
        caps = ctx.app.capabilities_for(ctx.pane.account_key)
        cands = [
            (c.name, ctx.app.lang.cmd(c.name).desc, False)
            for c in available_commands(caps)
            if c.name not in {"help", "shortcut"}
        ]
        cands.extend(
            (p, ctx.app.lang.t(f"shortcut_act_{p}"), False) for p in EXTRA_BINDABLE_ACTIONS
        )
        return ctx.make_picker("/shortcut-edit action", _filter_candidates(ctx, cands))
    if ctx.arg_index == 1:
        return ctx.make_picker(
            "/shortcut-edit key",
            _filter_candidates(ctx, [("clear", ctx.app.lang.t("shortcut_clear_existing"), False)]),
        )
    return None


async def _complete_tag_remove(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    tags = await ctx.app.completion_cache.get_tags(ctx.app.backend)
    cands = [(t.name, t.value[:40], False) for t in tags]
    return ctx.make_picker("/tag-remove options", _filter_candidates(ctx, cands))


ArgCompleter = Callable[[ArgCtx], Awaitable[PickerModel | None]]

_ARG_COMPLETERS: dict[str, ArgCompleter] = {
    "account-add": _complete_account_add_or_cookies,
    "account-cookies": _complete_account_add_or_cookies,
    "account-update": _complete_account_name,
    "account-disable": _complete_account_name,
    "account-enable": _complete_account_name,
    "account-remove": _complete_account_name,
    "account-auth": _complete_account_name,
    "account-logout": _complete_account_name,
    "account-status": _complete_account_name,
    "auth": _complete_auth,
    "model": _complete_model,
    "effort": _complete_effort,
    "theme": _complete_theme,
    "lang": _complete_lang,
    "chat-open": _complete_chat_open,
    "chat-move": _complete_project_cmd,
    "project-info": _complete_project_cmd,
    "project-chat-list": _complete_project_cmd,
    "project-chat-open": _complete_project_chat_open,
    "project-chat-new": _complete_project_cmd,
    "project-rename": _complete_project_cmd,
    "project-delete": _complete_project_cmd,
    "project-instructions": _complete_project_cmd,
    "project-files": _complete_project_cmd,
    "project-attach": _complete_project_cmd,
    "project-detach": _complete_project_cmd,
    "attach": _complete_attach,
    "attach-remove": _complete_attach_remove,
    "attach-download": _complete_attach_download,
    "artifact-open": _complete_artifact,
    "artifact-download": _complete_artifact,
    "download-remove": _complete_download_remove,
    "help": _complete_help,
    "search": _complete_search,
    "select": _complete_select,
    "pane-focus": _complete_pane_focus,
    "shortcut-edit": _complete_shortcut_edit,
    "tag-remove": _complete_tag_remove,
}


async def build_slash_picker(app: SiopeApp, text: str, cursor: int) -> PickerModel | None:
    """Build live inline `/` command or argument completion picker above composer."""
    if not text.startswith("/") or "\n" in text:
        return None
    before = text[:cursor]
    if not before or " " not in before:
        prefix = before[1:]
        pane = app.workspace.focused
        caps = app.capabilities_for(pane.account_key)
        matches = match_commands(
            prefix,
            capabilities=caps,
            turn_selection_only=(pane.selected_turn_index is not None),
        )
        if not matches:
            return None
        items = [
            PickerOption(
                id=cmd.name,
                label=f"/{cmd.name}",
                detail=app.lang.cmd(cmd.name).desc,
                right_hint=app.shortcuts.key_for(cmd.name),
                payload=f"/{cmd.name}",
            )
            for cmd in matches
        ]
        return PickerModel(
            mode="ac_slash",
            title="Commands",
            items=items,
            replace_span=(0, len(before)),
        )

    cmd_part, arg_tail = before[1:].split(" ", 1)
    cmd_name = cmd_part.strip().lower()
    tokens, trailing_space = _split_arg_tail(arg_tail)
    arg_index = len(tokens) if trailing_space else max(0, len(tokens) - 1)
    raw_q = "" if trailing_space or not tokens else tokens[-1]
    ctx = ArgCtx(
        app=app,
        pane=app.workspace.focused,
        cmd_name=cmd_name,
        before=before,
        arg_index=arg_index,
        q=raw_q.lower(),
        raw_q=raw_q,
        tokens=tokens,
        prefix_tokens=tokens if trailing_space else tokens[:-1],
    )
    handler = _ARG_COMPLETERS.get(cmd_name)
    if handler is not None:
        return await handler(ctx)

    cmd_def = COMMAND_BY_NAME.get(cmd_name)
    if cmd_def is not None and cmd_def.fixed_args and arg_index == 0:
        cands = [(arg, "", False) for arg in cmd_def.fixed_args]
        return ctx.make_picker(f"/{cmd_name} options", _filter_candidates(ctx, cands))
    return None


async def build_at_picker(app: SiopeApp, text: str, cursor: int) -> PickerModel | None:
    """Build live `@` tag / chained `@project:"..."@chat:"..."` autocomplete picker."""
    query = active_at_query(text, cursor)
    if query is None:
        return None
    token_start, raw_token, segs = query
    # Closing picker after an atom is accepted; user types `@` immediately to continue chaining.
    if raw_token in app.composer.accepted_tag_raws:
        return None
    pane = app.workspace.focused

    # Trailing `@` immediately after an existing segment opens chain completion
    if raw_token.endswith("@") and segs:
        last = segs[-1]
        chain_opts: list[tuple[str, str]] = []
        if last.kind == "project" and last.value:
            chain_opts = [("chat:", f"Select chat inside {last.value}")]
        elif last.kind == "chat" and last.value:
            chain_opts = [
                ("name", "Insert chat title"),
                ("contents", "Embed full chat JSON on send"),
            ]
        elif last.kind == "artifact" and last.value:
            chain_opts = [
                ("name", "Insert artifact filename"),
                ("size", "Insert artifact size"),
                ("hash", "Insert artifact id/hash"),
            ]
        if not chain_opts:
            return None
        prefix_base = raw_token[:-1]
        return PickerModel(
            mode="ac_tag_chain",
            title="Chain @ tag",
            items=[
                PickerOption(
                    id=suffix,
                    label=f"@{suffix}",
                    detail=desc,
                    payload=f"{prefix_base}@{suffix}",
                )
                for suffix, desc in chain_opts
            ],
            replace_span=(token_start, cursor),
            is_tag=True,
        )

    # Filter value inside `@kind:prefix`
    if ":" in raw_token:
        before_colon, val_prefix = raw_token.rsplit(":", 1)
        kind = before_colon.split("@")[-1].lower()
        q = val_prefix.strip('"').lower()
        base_chain = raw_token[: raw_token.rfind("@")]
        options: list[PickerOption] = []

        if kind == "project" and pane.account_key:
            for p in await app.completion_cache.get_projects(app.backend, pane.account_key):
                if not q or q in p.name.lower():
                    options.append(
                        PickerOption(
                            id=p.id,
                            label=p.name,
                            detail="project",
                            payload=f"{base_chain}@project:{format_tag_value(p.name)}",
                        )
                    )
        elif kind == "chat" and pane.account_key:
            proj_name = next((s.value for s in segs if s.kind == "project" and s.value), None)
            proj_id: str | None = None
            if proj_name:
                projs = await app.completion_cache.get_projects(app.backend, pane.account_key)
                match_p = next((p for p in projs if p.name.lower() == proj_name.lower()), None)
                proj_id = match_p.id if match_p else None
            chats = (
                await app.completion_cache.get_project_chats(app.backend, pane.account_key, proj_id)
                if proj_id
                else await app.completion_cache.get_chats(app.backend, pane.account_key, limit=5000)
            )
            for ch in chats:
                if not q or q in ch.title.lower():
                    options.append(
                        PickerOption(
                            id=ch.id,
                            label=ch.title,
                            detail="chat",
                            payload=f"{base_chain}@chat:{format_tag_value(ch.title)}",
                        )
                    )
        elif kind in {"artifact", "attach"}:
            seen: set[str] = set()
            for msg in reversed(pane.messages):
                pool = msg.artifacts if kind == "artifact" else msg.attachments
                for entry in pool:
                    if entry.name in seen or (q and q not in entry.name.lower()):
                        continue
                    seen.add(entry.name)
                    options.append(
                        PickerOption(
                            id=entry.id,
                            label=entry.name,
                            detail=entry.mime_type if kind == "artifact" else "uploaded file",
                            payload=f"{base_chain}@{kind}:{format_tag_value(entry.name)}",
                        )
                    )

        if not options:
            return None
        return PickerModel(
            mode="ac_tag_value",
            title=f"@{kind} matches",
            items=options[:10],
            replace_span=(token_start, cursor),
            is_tag=True,
        )

    # Root `@...` tag list (built-in + custom user tags)
    prefix = raw_token[1:].lower()
    root_items: list[PickerOption] = []
    for name, desc in BUILTIN_ROOT_TAGS:
        if not prefix or prefix in name:
            insertion = f"@{name}:" if name != "sources" else "@sources"
            root_items.append(
                PickerOption(id=name, label=f"@{name}", detail=desc, payload=insertion)
            )
    for custom in await app.completion_cache.get_tags(app.backend):
        if not prefix or prefix in custom.name.lower():
            root_items.append(
                PickerOption(
                    id=custom.name,
                    label=f"@{custom.name}",
                    detail=custom.value[:48],
                    payload=f"@{custom.name}",
                )
            )
    if not root_items:
        return None
    return PickerModel(
        mode="ac_tag_root",
        title="Context @ Tags",
        items=root_items[:10],
        replace_span=(token_start, cursor),
        is_tag=True,
    )
