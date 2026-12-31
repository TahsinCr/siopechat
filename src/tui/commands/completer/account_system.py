"""Account, auth, model, effort, theme, lang, shortcut, help, search, and tag argument completers."""

from __future__ import annotations

from ...audio import (
    eligible_voice_accounts,
    get_voice_account_setting,
    get_voice_language_setting,
)
from ...lang import available_locales, locale_label
from ...shortcuts import EXTRA_BINDABLE_ACTIONS
from ...theme import available_theme_names, theme_label
from ...widgets.picker import PickerModel, PickerOption
from ..entities import disambiguate_entities, entity_matches_query, filter_by_scope
from ..flags import parse_flags_for_command
from ..registry import TOOL_CAPABILITY_BY_NAME, available_commands
from .core import (
    ArgCompleter,
    ArgCtx,
    active_effort_id,
    eligible_models_for_pane,
    filter_candidates,
    find_model_entry,
    format_model_title,
    path_picker,
    quote_double,
    sort_models_latest_first,
)

_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("chatgpt", "OpenAI ChatGPT"),
    ("gemini", "Google Gemini"),
    ("claude", "Anthropic Claude"),
    ("grok", "xAI Grok"),
)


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
    discovered = [
        getattr(bp, "browser", None)
        or getattr(bp, "cookie_backend", None)
        or getattr(bp, "family", None)
        for bp in profiles
    ]
    discovered = [str(b) for b in discovered if b and b != "chromium"]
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
    for b in [*discovered, "chrome", "chromium", "brave", "edge", "firefox", "arc", "safari"]:
        if b not in seen and (not ctx.q or ctx.q in b.lower()):
            seen.add(b)
            opts.append(PickerOption(id=b, label=b, detail="browser", payload=ctx.payload(b)))
    return opts[:10]


async def _profile_options(ctx: ArgCtx, browser: str | None) -> list[PickerOption]:
    profiles = await ctx.app.completion_cache.get_browser_profiles(ctx.app.backend)
    target_browser = (browser or "").strip().lower()
    if target_browser in ("", "default", "auto", "__default_browser__"):
        target_browser = ""
    filtered = [
        bp
        for bp in profiles
        if not target_browser
        or (getattr(bp, "browser", "") or "").lower() == target_browser
        or (getattr(bp, "cookie_backend", "") or "").lower() == target_browser
        or (getattr(bp, "family", "") or "").lower() == target_browser
    ]
    opts: list[PickerOption] = []
    if not ctx.q or "auto".startswith(ctx.q) or "all".startswith(ctx.q):
        opts.append(
            PickerOption(
                id="__auto_profile__",
                label="(auto / try all)",
                detail="try profiles in order until found",
                payload=ctx.prefix_only_payload(),
            )
        )
    seen_ids: set[tuple[str, str]] = set()
    for bp in filtered:
        pid = str(getattr(bp, "profile_id", "default") or "default")
        pname = str(getattr(bp, "profile_name", "") or pid)
        bname = str(
            getattr(bp, "browser", "")
            or getattr(bp, "cookie_backend", "")
            or getattr(bp, "family", "")
        )
        key = (bname, pid)
        if key in seen_ids:
            continue
        seen_ids.add(key)
        if ctx.q and ctx.q not in pid.lower() and ctx.q not in pname.lower():
            continue
        detail = f"{bname} · {pid}" + (" · default" if getattr(bp, "is_default", False) else "")
        opts.append(
            PickerOption(
                id=pid,
                label=pname,
                detail=detail,
                payload=ctx.payload(pid, quote_if_spaces=True),
            )
        )
    return opts[:10]


async def _complete_account_name(ctx: ArgCtx) -> PickerModel | None:
    parsed_prefix = parse_flags_for_command(ctx.cmd_name, ctx.prefix_tokens, allow_partial=False)
    all_tokens = [*ctx.prefix_tokens, *([ctx.raw_q] if ctx.raw_q else [])]
    parsed_all = parse_flags_for_command(ctx.cmd_name, all_tokens, allow_partial=True)
    provider_q = parsed_all.get("wp")
    accs = await ctx.app.completion_cache.get_accounts(ctx.app.backend)
    scoped = filter_by_scope(accs, account_fn=lambda a: a.key, provider_q=provider_q, fuzzy=True)
    meta_map = disambiguate_entities(
        scoped,
        id_fn=lambda a: a.key,
        name_fn=lambda a: a.label or a.provider,
        account_fn=lambda a: a.key,
    )
    if ctx.cmd_name == "account-delete":
        already = {t.strip("\"`'").lower() for t in parsed_prefix.positional}
        prefix = ctx.before if not ctx.raw_q else ctx.before[: len(ctx.before) - len(ctx.raw_q)]
        items = [
            PickerOption(
                id=a.key,
                label=a.key,
                detail=f"{a.label or a.provider} · {'enabled' if a.enabled else 'disabled'}",
                provider=a.provider,
                active=(a.key == ctx.pane.account_key),
                payload=f"{prefix}{quote_double(a.key)}",
            )
            for a in scoped
            if a.key.lower() not in already
            and meta_map[a.key].short_suffix.lower() not in already
            and (a.label or "").lower() not in already
            and entity_matches_query(
                ctx.q, entity_id=a.key, name=a.label or a.provider, account_key=a.key
            )
        ]
        model = ctx.make_picker('/account-delete "<account>"', items)
        if model is not None:
            model.no_trailing_space = True
        return model
    if not parsed_prefix.positional:
        items = [
            PickerOption(
                id=a.key,
                label=a.key,
                detail=f"{a.label or a.provider} · {'enabled' if a.enabled else 'disabled'}",
                provider=a.provider,
                active=(a.key == ctx.pane.account_key),
                payload=ctx.payload(a.key),
            )
            for a in scoped
            if entity_matches_query(
                ctx.q, entity_id=a.key, name=a.label or a.provider, account_key=a.key
            )
        ]
        return ctx.make_picker(f"/{ctx.cmd_name} account", items)
    return None


async def _complete_account_add(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index == 1:
        return ctx.make_picker(f"/{ctx.cmd_name} provider", _provider_options(ctx))
    if ctx.arg_index == 2:
        return await path_picker(ctx, title="/account-add cookies file")
    return None


async def _complete_auth(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index == 0:
        opts = (
            [
                PickerOption(
                    id="login",
                    label="login",
                    detail="open temporary browser window to log in",
                    payload=ctx.payload("login"),
                )
                for _ in (0,)
                if not ctx.q or "login".startswith(ctx.q)
            ]
            + [
                PickerOption(
                    id="all",
                    label="all",
                    detail="scan all providers across browser profiles",
                    payload=ctx.payload("all"),
                )
                for _ in (0,)
                if not ctx.q or "all".startswith(ctx.q)
            ]
            + _provider_options(ctx)
        )
        return ctx.make_picker("/auth provider or login (optional)", opts)
    first = ctx.prefix_tokens[0].lower() if ctx.prefix_tokens else ""
    if first == "login":
        if ctx.arg_index == 1:
            return ctx.make_picker("/auth login provider", _provider_options(ctx))
        if ctx.arg_index == 2:
            return ctx.make_picker("/auth login browser (optional)", await _browser_options(ctx))
        if ctx.arg_index == 3:
            browser = ctx.prefix_tokens[2] if len(ctx.prefix_tokens) > 2 else None
            return ctx.make_picker(
                "/auth login profile (optional)", await _profile_options(ctx, browser)
            )
        return None
    if ctx.arg_index == 1:
        return ctx.make_picker("/auth browser (optional)", await _browser_options(ctx))
    if ctx.arg_index == 2:
        browser = ctx.prefix_tokens[1] if len(ctx.prefix_tokens) > 1 else None
        return ctx.make_picker("/auth profile (optional)", await _profile_options(ctx, browser))
    return None


async def _complete_model(ctx: ArgCtx) -> PickerModel | None:
    pairs = await eligible_models_for_pane(ctx.app, ctx.pane, prefer_cache=True)
    if not pairs:
        return None
    multi_acc = len({a.key for a, _ in pairs}) > 1
    wm_accounts = {a.key for a, m in pairs if getattr(m, "work_mode", False)}
    if ctx.arg_index == 0:
        items = [
            PickerOption(
                id=f"{acc.key}:{m.id}",
                label=m.id,
                detail=(
                    f"{format_model_title(m, has_work_mode=acc.key in wm_accounts)} · {acc.label or acc.provider}"
                    if multi_acc
                    else format_model_title(m, has_work_mode=acc.key in wm_accounts)
                ),
                provider=m.provider,
                active=(
                    acc.key == ctx.pane.account_key
                    and (m.id == ctx.pane.model or ctx.pane.model in getattr(m, "_member_ids", ()))
                ),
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
    models = sort_models_latest_first(
        await ctx.app.completion_cache.get_models(
            ctx.app.backend, ctx.pane.account_key, prefer_cache=True
        )
    )
    current = find_model_entry(models, ctx.pane.model) or (models[0] if models else None)
    if current is None or not current.efforts:
        return None
    cur_eff = active_effort_id(current, ctx.pane.model, ctx.pane.effort)
    items = [
        PickerOption(
            id=e.id,
            label=e.name,
            detail=e.name,
            active=(e.id == cur_eff),
            payload=ctx.payload(e.id),
        )
        for e in current.efforts
        if not ctx.q or ctx.q in e.id.lower() or ctx.q in e.name.lower()
    ]
    return ctx.make_picker(f"/effort ({current.id})", items)


async def _complete_theme(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    items = []
    for name in available_theme_names(extra_dirs=ctx.app._theme_dirs):
        label = theme_label(name, extra_dirs=ctx.app._theme_dirs)
        if not ctx.q or ctx.q in name.lower() or ctx.q in label.lower():
            items.append(
                PickerOption(
                    id=name,
                    label=name,
                    detail=label,
                    active=(name == ctx.app.app_theme.name),
                    payload=ctx.payload(name),
                )
            )
    return ctx.make_picker("/theme options", items, limit=None)


async def _complete_lang(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    items = []
    for c in available_locales(extra_dirs=ctx.app._lang_dirs):
        label = locale_label(c)
        if not ctx.q or c.startswith(ctx.q) or ctx.q in label.lower():
            items.append(
                PickerOption(
                    id=c,
                    label=c,
                    detail=label,
                    active=(c == ctx.app.lang.locale),
                    payload=ctx.payload(c),
                )
            )
    return ctx.make_picker("/lang options", items, limit=None)


async def _complete_help(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    caps = ctx.app.capabilities_for(ctx.pane.account_key)
    cands = [(c.name, ctx.app.lang.cmd(c.name).desc, False) for c in available_commands(caps)]
    return ctx.make_picker("/help options", filter_candidates(ctx, cands))


async def _complete_tool(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    caps = ctx.app.capabilities_for(ctx.pane.account_key)
    has_tool_caps = bool(caps and any(c in caps for c in TOOL_CAPABILITY_BY_NAME.values()))
    all_tools = (
        ("none", "Disable tool"),
        ("web", "Web search"),
        ("research", "Deep research"),
        ("image", "Image generation"),
    )
    items: list[PickerOption] = []
    cur = ctx.pane.active_tool or "none"
    for name, desc in all_tools:
        req_cap = TOOL_CAPABILITY_BY_NAME.get(name)
        if has_tool_caps and req_cap is not None and caps is not None and req_cap not in caps:
            continue
        if ctx.q and ctx.q not in name and ctx.q not in desc.lower():
            continue
        items.append(
            PickerOption(
                id=name,
                label=name,
                detail=desc,
                active=(name == cur),
                payload=ctx.payload(name),
            )
        )
    return ctx.make_picker("/tool options", items)


async def _complete_search(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index < 1:
        return None
    cands = [
        ("all", "Search everything", False),
        ("chats", "Chat titles", False),
        ("messages", "Message bodies", False),
        ("projects", "Projects", False),
        ("artifacts", "AI artifacts", False),
        ("sources", "Web sources", False),
    ]
    return ctx.make_picker("/search scope", filter_candidates(ctx, cands, limit=10))


async def _complete_select(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    cands = [
        (str(idx), " ".join((u_msg.text if u_msg else "").split())[:48] or f"Turn #{idx}", False)
        for idx, (u_msg, _ais) in enumerate(ctx.pane.turns())
    ]
    return ctx.make_picker("/select turn", filter_candidates(ctx, cands, limit=10))


async def _complete_pane_focus(ctx: ArgCtx) -> PickerModel | None:
    max_arg = 1 if ctx.cmd_name == "panel-move" else 0
    if ctx.arg_index > max_arg:
        return None
    cands = [(str(i), f"Pane #{i}", False) for i in range(len(ctx.app.workspace.pane_ids()))]
    return ctx.make_picker(f"/{ctx.cmd_name} options", filter_candidates(ctx, cands, limit=10))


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
        return ctx.make_picker("/shortcut-edit action", filter_candidates(ctx, cands))
    if ctx.arg_index == 1:
        return ctx.make_picker(
            "/shortcut-edit key",
            filter_candidates(ctx, [("clear", ctx.app.lang.t("shortcut_clear_existing"), False)]),
        )
    return None


async def _complete_tag_remove(ctx: ArgCtx) -> PickerModel | None:
    tags = await ctx.app.completion_cache.get_tags(ctx.app.backend)
    already = {t.strip("\"`'").lstrip("@").lower() for t in ctx.prefix_tokens}
    prefix = ctx.before if not ctx.raw_q else ctx.before[: len(ctx.before) - len(ctx.raw_q)]
    items = [
        PickerOption(
            id=t.name,
            label=t.name,
            detail=t.value[:40],
            payload=f"{prefix}{quote_double(t.name)}",
        )
        for t in tags
        if t.name.lower() not in already and (not ctx.q or ctx.q in t.name.lower())
    ]
    model = ctx.make_picker('/tag-remove "<name>"', items)
    if model is not None:
        model.no_trailing_space = True
    return model


async def _complete_voice_lang_values(ctx: ArgCtx, *, flag_prefix: str = "") -> list[PickerOption]:
    cfg = await ctx.app.backend.settings.get()
    configured = get_voice_language_setting(cfg.extra)
    q = ctx.q[len(flag_prefix) :] if (flag_prefix and ctx.q.startswith(flag_prefix)) else ctx.q
    items: list[PickerOption] = []
    if not q or "auto".startswith(q):
        val = f"{flag_prefix}auto"
        items.append(
            PickerOption(
                id="auto",
                label=val,
                detail="auto-detect language",
                active=(configured is None),
                payload=ctx.payload(val),
            )
        )
    for code in available_locales(extra_dirs=ctx.app._lang_dirs):
        label = locale_label(code)
        if not q or code.startswith(q) or q in label.lower():
            val = f"{flag_prefix}{code}"
            items.append(
                PickerOption(
                    id=code,
                    label=val,
                    detail=label,
                    active=(configured == code),
                    payload=ctx.payload(val),
                )
            )
    return items


async def _voice_account_options(
    ctx: ArgCtx,
    *,
    active_key: str | None,
) -> list[PickerOption]:
    accs = eligible_voice_accounts(await ctx.app.completion_cache.get_accounts(ctx.app.backend))
    return [
        PickerOption(
            id=a.key,
            label=a.key,
            detail=a.label or a.provider,
            provider=a.provider,
            active=(a.key == active_key),
            payload=ctx.payload(a.key),
        )
        for a in accs
        if not ctx.q or ctx.q in a.key.lower() or ctx.q in (a.label or "").lower()
    ]


async def _complete_voice_provider(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    cfg = await ctx.app.backend.settings.get()
    configured = get_voice_account_setting(cfg.extra)
    items: list[PickerOption] = []
    if not ctx.q or "auto".startswith(ctx.q):
        items.append(
            PickerOption(
                id="auto",
                label="auto",
                detail="follow focused chat account",
                active=(configured is None),
                payload=ctx.payload("auto"),
            )
        )
    items.extend(await _voice_account_options(ctx, active_key=configured))
    return ctx.make_picker("/voice-provider default STT account", items, limit=None)


async def _complete_voice_lang(ctx: ArgCtx) -> PickerModel | None:
    if ctx.arg_index != 0:
        return None
    items = await _complete_voice_lang_values(ctx)
    return ctx.make_picker("/voice-lang default STT language", items, limit=None)


async def _complete_voice(ctx: ArgCtx) -> PickerModel | None:
    if ctx.raw_q.startswith("-"):
        items = await _complete_voice_lang_values(ctx, flag_prefix="-lang:")
        return ctx.make_picker("/voice -lang:<code>", items, limit=12)
    parsed = parse_flags_for_command("voice", ctx.prefix_tokens)
    if len(parsed.positional) >= 1:
        items = await _complete_voice_lang_values(ctx, flag_prefix="-lang:")
        return ctx.make_picker("/voice optional -lang:<code>", items, limit=12)
    items = await _voice_account_options(ctx, active_key=ctx.pane.account_key)
    if not ctx.q or "-lang:".startswith(ctx.q):
        items.append(
            PickerOption(
                id="__flag_lang__",
                label="-lang:<code>",
                detail="override STT language hint for this recording",
                payload=ctx.payload("-lang:"),
            )
        )
    return ctx.make_picker("/voice account or -lang:<code>", items, limit=None)


async def _complete_voice_file(ctx: ArgCtx) -> PickerModel | None:
    if ctx.raw_q.startswith("-"):
        items = await _complete_voice_lang_values(ctx, flag_prefix="-lang:")
        return ctx.make_picker("/voice-file -lang:<code>", items, limit=12)
    parsed = parse_flags_for_command("voice-file", ctx.prefix_tokens)
    pos_idx = len(parsed.positional)
    if pos_idx == 0:
        return await path_picker(ctx, title="/voice-file audio path")
    if pos_idx == 1:
        items = await _voice_account_options(ctx, active_key=ctx.pane.account_key)
        return ctx.make_picker("/voice-file optional STT account", items, limit=None)
    return None


ACCOUNT_SYSTEM_COMPLETERS: dict[str, ArgCompleter] = {
    "account-add": _complete_account_add,
    "account-update": _complete_account_name,
    "account-disable": _complete_account_name,
    "account-enable": _complete_account_name,
    "account-delete": _complete_account_name,
    "account-verify": _complete_account_name,
    "account-status": _complete_account_name,
    "sync": _complete_account_name,
    "auth": _complete_auth,
    "model": _complete_model,
    "effort": _complete_effort,
    "tool": _complete_tool,
    "theme": _complete_theme,
    "lang": _complete_lang,
    "voice": _complete_voice,
    "voice-provider": _complete_voice_provider,
    "voice-lang": _complete_voice_lang,
    "voice-file": _complete_voice_file,
    "help": _complete_help,
    "search": _complete_search,
    "select": _complete_select,
    "pane-focus": _complete_pane_focus,
    "panel-move": _complete_pane_focus,
    "shortcut-edit": _complete_shortcut_edit,
    "tag-remove": _complete_tag_remove,
}
