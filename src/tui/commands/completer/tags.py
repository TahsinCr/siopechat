"""Live `/` command and `@tag` completion picker builders."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ...widgets.picker import PickerModel, PickerOption
from ..entities import disambiguate_entities, format_entity_detail
from ..flags import COMMAND_FLAGS, format_flag_value, parse_command_flags
from ..registry import COMMAND_BY_NAME, match_commands, quote_backtick
from ..tags import BUILTIN_ROOT_TAGS, active_at_query, format_tag_value
from .account_system import ACCOUNT_SYSTEM_COMPLETERS
from .chat_project import CHAT_PROJECT_COMPLETERS
from .core import ArgCompleter, ArgCtx, filter_candidates, quote_double, split_arg_tail

if TYPE_CHECKING:
    from ...app import SiopeApp

_DATE_FULLMATCH_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RECURRING_SCHEDULE_WORDS = frozenset({"daily", "weekdays", "weekly", "hourly"})
_AT_PICKER_LIMIT = 10

_ARG_COMPLETERS: dict[str, ArgCompleter] = {
    **ACCOUNT_SYSTEM_COMPLETERS,
    **CHAT_PROJECT_COMPLETERS,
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
    tokens, trailing_space = split_arg_tail(arg_tail)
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
    wants_flag_menu = ctx.raw_q in ("-", "--") or (
        ctx.raw_q.startswith("-") and ctx.raw_q.endswith((":", ':"', ":`"))
    )
    if handler is not None:
        if wants_flag_menu and (flag_picker := await _complete_command_flags(ctx)) is not None:
            return flag_picker
        result = await handler(ctx)
        if result is not None:
            return result
        if (flag_picker := await _complete_command_flags(ctx)) is not None:
            return flag_picker
        return None

    if (flag_picker := await _complete_command_flags(ctx)) is not None:
        return flag_picker

    cmd_def = COMMAND_BY_NAME.get(cmd_name)
    if (
        cmd_name in {"schedule-add", "schedule-edit"}
        and (sched_picker := await _complete_schedule_positional(ctx)) is not None
    ):
        return sched_picker
    if (
        cmd_name in {"schedule-enable", "schedule-disable", "schedule-delete"}
        and (cmd_name == "schedule-delete" or arg_index == 0)
        and (sched_picker := await _complete_schedule_target(ctx)) is not None
    ):
        return sched_picker
    if cmd_def is not None and cmd_def.fixed_args and arg_index == 0:
        cands = [(arg, "", False) for arg in cmd_def.fixed_args]
        return ctx.make_picker(f"/{cmd_name} options", filter_candidates(ctx, cands))
    return None


async def _complete_schedule_target(ctx: ArgCtx) -> PickerModel | None:
    """Live schedule picker for `/schedule-enable`, `/schedule-disable`, and `/schedule-delete`."""
    try:
        schedules = await ctx.app.backend.schedules.list()
    except Exception:
        return None
    if not schedules:
        return None
    if ctx.cmd_name == "schedule-enable":
        filtered = [s for s in schedules if not getattr(s, "enabled", True)]
        pool = filtered or list(schedules)
    elif ctx.cmd_name == "schedule-disable":
        filtered = [s for s in schedules if getattr(s, "enabled", True)]
        pool = filtered or list(schedules)
    else:
        pool = list(schedules)
    q_low = ctx.q.strip('"`')
    t = ctx.app.lang.t
    is_delete = ctx.cmd_name == "schedule-delete"
    already = {tok.strip("\"`'").lower() for tok in ctx.prefix_tokens} if is_delete else set()
    name_counts: dict[str, int] = {}
    if is_delete:
        for s in pool:
            nl = getattr(s, "name", "").lower()
            name_counts[nl] = name_counts.get(nl, 0) + 1
    prefix = ctx.before if not ctx.raw_q else ctx.before[: len(ctx.before) - len(ctx.raw_q)]
    items: list[PickerOption] = []
    for s in pool:
        name = getattr(s, "name", "")
        sid = getattr(s, "id", name)
        if not name:
            continue
        is_dup = is_delete and name_counts.get(name.lower(), 0) > 1
        if is_delete and (sid.lower() in already or (not is_dup and name.lower() in already)):
            continue
        if q_low and q_low not in name.lower() and q_low not in sid.lower():
            continue
        state_badge = (
            t("schedule_state_active")
            if getattr(s, "enabled", True)
            else t("schedule_state_paused")
        )
        expr_part = f"{getattr(s, 'kind', '')} {getattr(s, 'expr', '')}".strip()
        detail = f"{state_badge} · {expr_part}" if expr_part else state_badge
        if is_dup:
            detail = f"{sid} · {detail}"
        payload = (
            f"{prefix}{quote_double(sid if is_dup else name)}"
            if is_delete
            else ctx.payload(quote_backtick(name))
        )
        items.append(
            PickerOption(
                id=sid,
                label=name,
                detail=detail,
                payload=payload,
            )
        )
    model = ctx.make_picker(f'/{ctx.cmd_name} "<title>"', items) if items else None
    if model is not None and is_delete:
        model.no_trailing_space = True
    return model


async def _complete_schedule_positional(ctx: ArgCtx) -> PickerModel | None:
    """Friendly positional hints (title, timing, time, prompt, optional flags) for `/schedule-add` & `/schedule-edit`."""
    cmd = f"/{ctx.cmd_name}"
    pos = [t for t in ctx.prefix_tokens if not t.startswith("-")]
    if len(pos) == 0:
        if ctx.cmd_name == "schedule-edit":
            items: list[PickerOption] = []
            try:
                schedules = await ctx.app.backend.schedules.list()
            except Exception:
                schedules = []
            q_low = ctx.q.strip('"`')
            for s in schedules:
                name = getattr(s, "name", "")
                if not name:
                    continue
                if q_low and q_low not in name.lower():
                    continue
                items.append(
                    PickerOption(
                        id=getattr(s, "id", name),
                        label=name,
                        detail=f"{getattr(s, 'kind', '')} {getattr(s, 'expr', '')}".strip(),
                        payload=ctx.payload(quote_backtick(name)),
                    )
                )
            if not ctx.raw_q:
                if not items:
                    items.append(
                        PickerOption(
                            id="hint_title",
                            label='"[title]"',
                            detail=ctx.app.lang.t("schedule_edit_usage"),
                            payload=ctx.payload('"'),
                        )
                    )
                items.extend(_flag_options_for_command(ctx))
            return ctx.make_picker(f'{cmd} "<title>" [when] [prompt]', items) if items else None
        if ctx.raw_q:
            return None
        items = [
            PickerOption(
                id="hint_title",
                label='"[title]"',
                detail=ctx.app.lang.t("schedule_add_usage"),
                payload=ctx.payload('"'),
            ),
            *_flag_options_for_command(ctx),
        ]
        return ctx.make_picker(f'{cmd} "<title>" <when> "<prompt>"', items)
    if len(pos) == 1:
        cands = [
            ("daily", ctx.app.lang.t("flag_choice_t_daily"), False),
            ("weekdays", ctx.app.lang.t("flag_choice_t_weekdays"), False),
            ("weekly", ctx.app.lang.t("flag_choice_t_weekly"), False),
            ("hourly", ctx.app.lang.t("flag_choice_t_hourly"), False),
            ("03:00", ctx.app.lang.t("flag_choice_t_once"), False),
            ("09:00", ctx.app.lang.t("flag_choice_t_once"), False),
            ("30m", ctx.app.lang.t("flag_choice_t_once"), False),
            ("2h", ctx.app.lang.t("flag_choice_t_once"), False),
            ("1d", ctx.app.lang.t("flag_choice_t_once"), False),
            ("2026-12-25", "YYYY-MM-DD (09:00)", False),
            ("2026-12-25 14:30", "YYYY-MM-DD HH:MM", False),
        ]
        items = filter_candidates(ctx, cands)
        if not ctx.raw_q:
            items.extend(_flag_options_for_command(ctx))
        return ctx.make_picker(f'{cmd} "<title>" <when>', items) if items else None
    when_low = pos[1].lower()
    if len(pos) == 2 and when_low in _RECURRING_SCHEDULE_WORDS:
        times = [
            ("03:00", "", False),
            ("08:00", "", False),
            ("09:00", "", False),
            ("12:00", "", False),
            ("18:00", "", False),
            ("21:00", "", False),
        ]
        items = filter_candidates(ctx, times)
        return ctx.make_picker(f'{cmd} {pos[1]} <HH:MM> "<prompt>"', items) if items else None
    if len(pos) == 2 and _DATE_FULLMATCH_RE.fullmatch(pos[1]):
        if ctx.raw_q:
            times = [
                ("09:00", "", False),
                ("12:00", "", False),
                ("14:30", "", False),
                ("18:00", "", False),
                ("21:00", "", False),
            ]
            items = filter_candidates(ctx, times)
            return ctx.make_picker(f'{cmd} {pos[1]} [HH:MM] "<prompt>"', items) if items else None
        items = [
            PickerOption(
                id="hint_prompt",
                label='"[prompt]"',
                detail=ctx.app.lang.t("flag_desc_pr"),
                payload=ctx.payload('"'),
            ),
            *filter_candidates(
                ctx,
                [
                    ("09:00", "", False),
                    ("12:00", "", False),
                    ("14:30", "", False),
                    ("18:00", "", False),
                    ("21:00", "", False),
                ],
            ),
        ]
        return ctx.make_picker(f'{cmd} {pos[1]} [HH:MM] "<prompt>"', items)
    if not ctx.raw_q:
        needs_prompt = (len(pos) == 2) or (
            len(pos) == 3
            and (
                when_low in _RECURRING_SCHEDULE_WORDS or bool(_DATE_FULLMATCH_RE.fullmatch(pos[1]))
            )
        )
        items = []
        if needs_prompt:
            items.append(
                PickerOption(
                    id="hint_prompt",
                    label='"[prompt]"',
                    detail=ctx.app.lang.t("flag_desc_pr"),
                    payload=ctx.payload('"'),
                )
            )
        items.extend(_flag_options_for_command(ctx))
        title = f'{cmd} ... "<prompt>"' if needs_prompt else f"{cmd} flags"
        return ctx.make_picker(title, items) if items else None
    return None


def _flag_options_for_command(ctx: ArgCtx, q_low: str = "-") -> list[PickerOption]:
    """Return localized PickerOption entries for unused flags of `ctx.cmd_name`."""
    specs = COMMAND_FLAGS.get(ctx.cmd_name)
    if not specs:
        return []
    parsed = parse_command_flags(ctx.prefix_tokens, specs)
    flag_items: list[PickerOption] = []
    for spec in specs:
        if spec.takes_value and spec.name in parsed.values:
            continue
        if not spec.takes_value and spec.name in parsed.bools:
            continue
        short_tok = f"-{spec.name}:" if spec.takes_value else f"-{spec.name}"
        long_label = f"--{spec.long_name}" if spec.long_name else ""
        if q_low != "-" and not (
            short_tok.lower().startswith(q_low)
            or (long_label and long_label.lower().startswith(q_low))
        ):
            continue
        desc = ctx.app.lang.t(spec.description_key) if spec.description_key else ""
        detail = f"{long_label} — {desc}" if (long_label and desc) else (long_label or desc)
        flag_items.append(
            PickerOption(
                id=spec.name,
                label=short_tok,
                detail=detail,
                payload=ctx.payload(short_tok),
            )
        )
    return flag_items


async def _complete_command_flags(ctx: ArgCtx) -> PickerModel | None:
    """Universal flag & value-option completer for every command registered in COMMAND_FLAGS."""
    specs = COMMAND_FLAGS.get(ctx.cmd_name)
    if not specs:
        return None
    raw = ctx.raw_q
    if not raw.startswith("-"):
        return None

    # Value completion when user typed `-<flag>:<prefix>` or `--<long>:<prefix>`.
    if ":" in raw:
        prefix, val_q = raw.split(":", 1)
        flag_body = prefix[2:] if prefix.startswith("--") else prefix[1:]
        flag_low = flag_body.lower()
        spec = next(
            (
                s
                for s in specs
                if s.takes_value
                and (s.name.lower() == flag_low or (s.long_name or "").lower() == flag_low)
            ),
            None,
        )
        if spec is None:
            return None
        val_low = val_q.strip('"`').lower()
        items: list[PickerOption] = []
        if spec.choices:
            for ch in spec.choices:
                if not val_low or ch.lower().startswith(val_low) or val_low in ch.lower():
                    desc_key = f"flag_choice_{spec.name}_{ch}"
                    desc = ctx.app.lang.t(desc_key)
                    if desc == desc_key:
                        desc = ch
                    items.append(
                        PickerOption(
                            id=f"{spec.name}:{ch}",
                            label=f"-{spec.name}:{ch}",
                            detail=desc,
                            payload=ctx.payload(f"-{spec.name}:{ch}"),
                        )
                    )
        elif spec.examples:
            for ex in spec.examples:
                if not val_low or val_low in ex.lower():
                    val_tok = f"-{spec.name}:{format_flag_value(ex)}"
                    items.append(
                        PickerOption(
                            id=f"{spec.name}:{ex}",
                            label=ex,
                            detail=ctx.app.lang.t(spec.description_key)
                            if spec.description_key
                            else "",
                            payload=ctx.payload(val_tok),
                        )
                    )
        elif spec.name == "wp":
            for prov in ("chatgpt", "gemini", "claude", "grok"):
                if not val_low or prov.startswith(val_low) or val_low in prov:
                    tok = f"-wp:{format_flag_value(prov)}"
                    items.append(
                        PickerOption(
                            id=prov,
                            label=tok,
                            detail="provider",
                            provider=prov,
                            payload=ctx.payload(tok),
                        )
                    )
        elif spec.name == "a":
            parsed_ctx = parse_command_flags(ctx.prefix_tokens, specs)
            prov_filter = (parsed_ctx.get("wp") or "").strip().lower()
            for acc in await ctx.app.completion_cache.get_accounts(ctx.app.backend):
                if prov_filter and not acc.provider.lower().startswith(prov_filter):
                    continue
                if (
                    not val_low
                    or val_low in acc.key.lower()
                    or val_low in (acc.label or "").lower()
                ):
                    tok = f"-a:{format_flag_value(acc.key)}"
                    items.append(
                        PickerOption(
                            id=acc.key,
                            label=tok,
                            detail=acc.label or acc.provider,
                            provider=acc.provider,
                            payload=ctx.payload(tok),
                        )
                    )
                    if len(items) >= _AT_PICKER_LIMIT:
                        break
        elif spec.name == "p":
            parsed_ctx = parse_command_flags(ctx.prefix_tokens, specs)
            prov_filter = (parsed_ctx.get("wp") or "").strip().lower()
            acc_filter = (parsed_ctx.get("a") or "").strip().lower()
            projs = await ctx.app.completion_cache.get_all_projects(
                ctx.app.backend, prefer_account=ctx.pane.account_key
            )
            accounts = await ctx.app.completion_cache.get_accounts(ctx.app.backend)
            acc_labels = {a.key: (a.label or a.provider) for a in accounts}
            multi_acc = len({p.account_key for p in projs}) > 1
            meta_map = disambiguate_entities(
                projs,
                id_fn=lambda p: p.id,
                name_fn=lambda p: p.name,
                account_fn=lambda p: p.account_key,
            )
            for p in projs:
                ak_low = p.account_key.lower()
                if prov_filter and not ak_low.split(":", 1)[0].startswith(prov_filter):
                    continue
                if (
                    acc_filter
                    and acc_filter not in ak_low
                    and acc_filter not in acc_labels.get(p.account_key, "").lower()
                ):
                    continue
                meta = meta_map[p.id]
                if val_low and val_low not in f"{p.name} {p.id} {meta.short_suffix}".lower():
                    continue
                val_raw = meta.short_suffix if meta.dup_same_account else p.name
                tok = f"-p:{format_flag_value(val_raw)}"
                items.append(
                    PickerOption(
                        id=p.id,
                        label=p.name,
                        detail=format_entity_detail(
                            p.account_key,
                            acc_labels.get(p.account_key, p.account_key),
                            meta,
                            multi_acc=multi_acc,
                        ),
                        payload=ctx.payload(tok),
                    )
                )
                if len(items) >= _AT_PICKER_LIMIT:
                    break
        elif spec.name == "m":
            parsed_ctx = parse_command_flags(ctx.prefix_tokens, specs)
            target_acc = parsed_ctx.get("a") or ctx.pane.account_key
            if target_acc:
                for m in await ctx.app.completion_cache.get_models(ctx.app.backend, target_acc):
                    if not val_low or val_low in m.id.lower() or val_low in m.title.lower():
                        tok = f"-m:{format_flag_value(m.id)}"
                        items.append(
                            PickerOption(
                                id=m.id,
                                label=tok,
                                detail=m.title,
                                payload=ctx.payload(tok),
                            )
                        )
                        if len(items) >= _AT_PICKER_LIMIT:
                            break
        elif spec.name == "c":
            parsed_ctx = parse_command_flags(ctx.prefix_tokens, specs)
            explicit_acc = parsed_ctx.get("a")
            accounts = await ctx.app.completion_cache.get_accounts(ctx.app.backend)
            if explicit_acc:
                acc_low = explicit_acc.lower()
                matched = [
                    a
                    for a in accounts
                    if a.key.lower() == acc_low or (a.label or "").lower() == acc_low
                ]
                target_accounts = matched or [
                    type("_Acc", (), {"key": explicit_acc, "label": explicit_acc, "provider": ""})()
                ]
            else:
                target_accounts = list(accounts)
            for acc in target_accounts:
                if len(items) >= _AT_PICKER_LIMIT:
                    break
                try:
                    chats = await ctx.app.completion_cache.get_chats(
                        ctx.app.backend, acc.key, limit=30
                    )
                except Exception:
                    continue
                acc_lbl = getattr(acc, "label", "") or acc.key
                acc_lbl_low = acc_lbl.lower()
                meta_map = disambiguate_entities(
                    chats,
                    id_fn=lambda c: c.id,
                    name_fn=lambda c: c.title,
                    account_fn=lambda c: c.account_key,
                )
                for c in chats:
                    meta = meta_map[c.id]
                    if (
                        not val_low
                        or val_low in c.title.lower()
                        or val_low in c.id.lower()
                        or val_low in meta.short_suffix.lower()
                        or val_low in acc_lbl_low
                    ):
                        detail = format_entity_detail(
                            acc.key,
                            acc_lbl,
                            meta,
                            multi_acc=not explicit_acc,
                        )
                        tok = f"-c:{format_flag_value(c.id)}"
                        items.append(
                            PickerOption(
                                id=c.id,
                                label=c.title[:36],
                                detail=detail,
                                provider=getattr(acc, "provider", "") or None,
                                payload=ctx.payload(tok),
                            )
                        )
                        if len(items) >= _AT_PICKER_LIMIT:
                            break
        return ctx.make_picker(f"/{ctx.cmd_name} -{spec.name}:", items) if items else None

    # List available flags with clear short name + long meaning + localized description.
    flag_items = _flag_options_for_command(ctx, q_low=raw.lower())
    return ctx.make_picker(f"/{ctx.cmd_name} flags", flag_items) if flag_items else None


async def build_at_picker(app: SiopeApp, text: str, cursor: int) -> PickerModel | None:
    """Build live `@` tag / chained `@project:"..."@chat:"..."` autocomplete picker."""
    query = active_at_query(text, cursor)
    if query is None:
        return None
    token_start, raw_token, segs = query
    if raw_token in app.composer.accepted_tag_raws:
        return None
    pane = app.workspace.focused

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

    if ":" in raw_token:
        before_colon, val_prefix = raw_token.rsplit(":", 1)
        kind = before_colon.split("@")[-1].lower()
        q = val_prefix.strip('"`').lower()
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
                    if len(options) >= _AT_PICKER_LIMIT:
                        break
        elif kind == "chat" and pane.account_key:
            proj_name = next((s.value for s in segs if s.kind == "project" and s.value), None)
            proj_id: str | None = None
            if proj_name:
                projs = await app.completion_cache.get_projects(app.backend, pane.account_key)
                pn_low = proj_name.lower()
                match_p = next((p for p in projs if p.name.lower() == pn_low), None)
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
                    if len(options) >= _AT_PICKER_LIMIT:
                        break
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
                    if len(options) >= _AT_PICKER_LIMIT:
                        break
                if len(options) >= _AT_PICKER_LIMIT:
                    break

        if not options:
            return None
        return PickerModel(
            mode="ac_tag_value",
            title=f"@{kind} matches",
            items=options,
            replace_span=(token_start, cursor),
            is_tag=True,
        )

    prefix = raw_token[1:].lower()
    root_items: list[PickerOption] = []
    for name, desc in BUILTIN_ROOT_TAGS:
        if not prefix or prefix in name:
            insertion = f"@{name}:" if name != "sources" else "@sources"
            root_items.append(
                PickerOption(id=name, label=f"@{name}", detail=desc, payload=insertion)
            )
            if len(root_items) >= _AT_PICKER_LIMIT:
                break
    if len(root_items) < _AT_PICKER_LIMIT:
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
                if len(root_items) >= _AT_PICKER_LIMIT:
                    break
    if not root_items:
        return None
    return PickerModel(
        mode="ac_tag_root",
        title="Context @ Tags",
        items=root_items,
        replace_span=(token_start, cursor),
        is_tag=True,
    )
