"""`/schedule*` and `/backend-autostart` command handlers."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from ...datetime_fmt import format_timestamp
from ...state import EphemeralCard, PaneState
from ..flags import parse_flags_for_command
from ._shared import confirm_and_run_deletes, parse_multi_delete_queries, resolve_account_key

if TYPE_CHECKING:
    from ...app import SiopeApp

_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_DURATION_RE = re.compile(r"^(\d+)\s*([smhd])$", re.IGNORECASE)


def _parse_hhmm(text: str) -> tuple[int, int] | None:
    m = _HHMM_RE.match(text)
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def _parse_when(raw_kind: str | None, raw_when: str) -> tuple[str, str]:
    """Convert friendly schedule input into backend `(kind, expr)` using local system timezone."""
    text = raw_when.strip()
    kind = (raw_kind or "").strip().lower()

    # Relative duration (e.g. `30m`, `2h`, `1d`) -> one-shot UTC RFC3339.
    dm = _DURATION_RE.match(text)
    if dm:
        qty = int(dm.group(1))
        unit = dm.group(2).lower()
        delta = {
            "s": timedelta(seconds=qty),
            "m": timedelta(minutes=qty),
            "h": timedelta(hours=qty),
            "d": timedelta(days=qty),
        }[unit]
        target = datetime.now(timezone.utc) + delta
        return "once", target.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Friendly recurring types with local `HH:MM`.
    hhmm = _parse_hhmm(text)
    if kind == "daily":
        h, m = hhmm if hhmm else (9, 0)
        return "cron", f"{m} {h} * * *"
    if kind == "weekdays":
        h, m = hhmm if hhmm else (9, 0)
        return "cron", f"{m} {h} * * 1-5"
    if kind == "weekly":
        h, m = hhmm if hhmm else (9, 0)
        return "cron", f"{m} {h} * * 1"
    if kind == "hourly":
        m = hhmm[1] if hhmm else (int(text) if text.isdigit() and 0 <= int(text) <= 59 else 0)
        return "cron", f"{m} * * * *"

    # Plain `HH:MM` without explicit kind -> next local occurrence (`once`).
    if hhmm is not None and kind in {"", "once"}:
        now_local = datetime.now().astimezone()
        cand = now_local.replace(hour=hhmm[0], minute=hhmm[1], second=0, microsecond=0)
        if cand <= now_local:
            cand += timedelta(days=1)
        return "once", cand.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if kind == "cron":
        return "cron", text
    if (
        kind != "once"
        and len(text.split()) == 5
        and all(all(ch.isdigit() or ch in "*/,-" for ch in tok) for tok in text.split())
    ):
        return "cron", text
    # Accept `YYYY-MM-DD HH:MM`, `YYYY-MM-DD HH:MM:SS`, or bare `YYYY-MM-DD` (default 09:00 local).
    for pat in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(text, pat).astimezone().astimezone(timezone.utc)
            return "once", dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    if _DATE_RE.match(text):
        try:
            dt = (
                datetime.strptime(f"{text} 09:00", "%Y-%m-%d %H:%M")
                .astimezone()
                .astimezone(timezone.utc)
            )
            return "once", dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return "once", text


def _find_schedule_by_title_or_id(items: tuple[Any, ...], query: str) -> Any | None:
    q = query.strip().lower()
    for s in items:
        if s.id.lower() == q or s.name.lower() == q:
            return s
    for s in items:
        if q in s.name.lower():
            return s
    return None


def _format_schedules_card(app: SiopeApp, items: tuple[Any, ...], missed_default: str) -> str:
    fmt = app.date_time_format
    t = app.lang.t
    lines = [
        f"# {t('schedule_card_heading')}",
        "",
        f"- **{t('schedule_default_missed')}:** `{missed_default}`",
        "",
    ]
    if not items:
        lines.append(f"_{t('schedule_empty')}_")
        return "\n".join(lines)
    for s in items:
        state_badge = t("schedule_state_active") if s.enabled else t("schedule_state_paused")
        next_str = format_timestamp(s.next_run_at_utc, fmt)
        lines.append(f"## {s.name} (`{state_badge}`)")
        lines.append(f"- **ID:** `{s.id}`")
        lines.append(f"- **{t('schedule_label_schedule')}:** `{s.kind}` · `{s.expr}`")
        lines.append(f"- **{t('schedule_label_next_run')}:** `{next_str}`")
        lines.append(f"- **{t('schedule_label_missed_policy')}:** `{s.misfire_policy}`")
        if s.account_key:
            lines.append(f"- **{t('schedule_label_account')}:** `{s.account_key}`")
        if s.model:
            lines.append(f"- **{t('schedule_label_model')}:** `{s.model}`")
        if s.chat_id == "__temp__":
            lines.append(f"- **{t('schedule_label_chat')}:** `{t('schedule_label_temporary')}`")
        elif s.chat_id:
            lines.append(f"- **{t('schedule_label_chat')}:** `{s.chat_id}`")
        if s.prompt:
            lines.append(f"- **{t('schedule_label_prompt')}:** {s.prompt}")
        if s.last_status:
            lines.append(f"- **{t('schedule_label_last_status')}:** `{s.last_status}`")
        lines.append("")
    lines.append(t("schedule_close_hint"))
    return "\n".join(lines)


async def _refresh_open_schedules_card(app: SiopeApp, pane: PaneState) -> None:
    card_title = app.lang.t("schedule_card_title")
    if (
        pane.ephemeral_card is None
        or pane.ephemeral_card.kind != "help"
        or pane.ephemeral_card.title != card_title
    ):
        return
    try:
        items = await app.backend.schedules.list()
        settings = await app.backend.settings.get()
    except Exception:
        return
    pane.ephemeral_card = EphemeralCard(
        title=card_title,
        body=_format_schedules_card(app, items, settings.default_misfire_policy),
        kind="help",
    )
    app.sync_ui()


async def _h_schedule_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    card_title = app.lang.t("schedule_card_title")
    if (
        pane.ephemeral_card is not None
        and pane.ephemeral_card.kind == "help"
        and pane.ephemeral_card.title == card_title
    ):
        pane.ephemeral_card = None
        app.sync_ui()
        return
    try:
        items = await app.backend.schedules.list()
        settings = await app.backend.settings.get()
    except Exception as exc:
        app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
        return
    pane.ephemeral_card = EphemeralCard(
        title=card_title,
        body=_format_schedules_card(app, items, settings.default_misfire_policy),
        kind="help",
    )
    app.sync_ui()


async def _maybe_prompt_autostart(app: SiopeApp) -> None:
    if app.tui_config.daemon_autostart_prompted:
        return
    try:
        settings = await app.backend.settings.get()
    except Exception:
        return
    if settings.daemon_start_on_boot:
        return
    app.pickers.open_confirm_picker(
        question=app.lang.t("autostart_prompt_question"),
        yes_label=app.lang.t("yes"),
        no_label=app.lang.t("no"),
        on_yes=lambda: _apply_autostart_choice(app, True),
        on_no=lambda: _apply_autostart_choice(app, False),
    )


async def _apply_autostart_choice(app: SiopeApp, enable: bool) -> None:
    app.tui_config.daemon_autostart_prompted = True
    app.save_tui_config()
    if enable:
        await app.backend.set_autostart(True)
        app.notify_toast(app.lang.t("toast_autostart_enabled"))
    else:
        app.notify_toast(app.lang.t("toast_autostart_kept_off"))


_SCHEDULE_KEYWORDS = frozenset({"once", "daily", "weekdays", "weekly", "hourly", "cron"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _extract_positional_schedule(
    pos: list[str],
    explicit_kind: str | None,
    explicit_when: str | None,
    explicit_prompt: str | None,
) -> tuple[str | None, str, str]:
    """Support both flag-based and natural positional `/schedule-add` & `/schedule-edit` syntax."""
    title_rest = pos[1:]
    kind = explicit_kind
    when = explicit_when or ""
    prompt = explicit_prompt or ""

    if not when and title_rest:
        first = title_rest[0].strip()
        first_low = first.lower()
        if first_low in _SCHEDULE_KEYWORDS and len(title_rest) >= 2:
            kind = kind or first_low
            when = title_rest[1].strip()
            if not prompt:
                prompt = " ".join(title_rest[2:]).strip()
        elif _DATE_RE.match(first) and len(title_rest) >= 2 and _parse_hhmm(title_rest[1].strip()):
            when = f"{first} {title_rest[1].strip()}"
            if not prompt:
                prompt = " ".join(title_rest[2:]).strip()
        else:
            when = first
            if not prompt:
                prompt = " ".join(title_rest[1:]).strip()
    elif not prompt and title_rest:
        prompt = " ".join(title_rest).strip()

    return kind, when, prompt


_TEMP_CHAT_SENTINEL = "__temp__"


def _resolve_schedule_chat(
    parsed: Any,
    pane: PaneState,
    *,
    is_edit: bool,
) -> tuple[bool, str | None]:
    """Return `(should_set, chat_id)` with precedence: `-c` > `-nc` > `-tc` > default."""
    if parsed.get("c"):
        return True, parsed.get("c")
    if parsed.has("nc"):
        return True, None
    if parsed.has("tc"):
        return True, _TEMP_CHAT_SENTINEL
    if is_edit:
        return False, None
    # On create: attach to the currently open chat if any; welcome screen defaults to new persistent chat.
    return True, (pane.chat_id or None)


async def _h_schedule_add(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command("schedule-add", args)
    title = parsed.positional[0] if parsed.positional else ""
    raw_kind, when, prompt = _extract_positional_schedule(
        parsed.positional,
        parsed.get("t"),
        parsed.get("w"),
        parsed.get("pr"),
    )
    if not title or not when or not prompt:
        app.notify_toast(app.lang.t("schedule_add_usage"))
        return
    kind, expr = _parse_when(raw_kind, when)
    _, chat_id = _resolve_schedule_chat(parsed, pane, is_edit=False)
    raw_acc = parsed.get("a")
    target_acc = await resolve_account_key(app, raw_acc) if raw_acc else pane.account_key
    if raw_acc and getattr(app, "_last_resolve_ambiguous", False):
        return
    try:
        settings = await app.backend.settings.get()
        missed = parsed.get("ms") or settings.default_misfire_policy
        notify_flag = (parsed.get("n") or "on").lower() != "off"
        rec = await app.backend.schedules.create(
            title,
            expr,
            kind=kind,
            misfire_policy=missed,
            account_key=target_acc,
            chat_id=chat_id,
            model=parsed.get("m") or pane.model,
            effort=parsed.get("e") or pane.effort,
            prompt=prompt,
            notify=notify_flag,
        )
    except Exception as exc:
        app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
        return
    if chat_id == _TEMP_CHAT_SENTINEL:
        app.notify_toast(app.lang.t("toast_schedule_created_temp", name=rec.name))
    elif chat_id:
        chat_label = (
            getattr(pane, "chat_title", None) or getattr(pane, "title", None) or chat_id
            if chat_id == pane.chat_id
            else chat_id
        )
        app.notify_toast(app.lang.t("toast_schedule_created_chat", name=rec.name, chat=chat_label))
    else:
        app.notify_toast(app.lang.t("toast_schedule_created_new", name=rec.name))
    await _maybe_prompt_autostart(app)


async def _h_schedule_edit(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command("schedule-edit", args)
    if not parsed.positional:
        app.notify_toast(app.lang.t("schedule_edit_usage"))
        return
    try:
        items = await app.backend.schedules.list()
    except Exception as exc:
        app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
        return
    target = _find_schedule_by_title_or_id(items, parsed.positional[0])
    if target is None:
        app.notify_toast(app.lang.t("toast_schedule_not_found", name=parsed.positional[0]))
        return
    raw_kind, when, prompt = _extract_positional_schedule(
        parsed.positional,
        parsed.get("t"),
        parsed.get("w"),
        parsed.get("pr"),
    )
    fields: dict[str, Any] = {}
    if when:
        kind, expr = _parse_when(raw_kind or target.kind, when)
        fields["kind"] = kind
        fields["expr"] = expr
    elif raw_kind:
        rk = raw_kind.strip().lower()
        if rk in {"daily", "weekdays", "weekly", "hourly"}:
            kind, expr = _parse_when(rk, "")
            fields["kind"] = kind
            fields["expr"] = expr
        elif rk in {"once", "cron"}:
            fields["kind"] = rk
    if prompt:
        fields["prompt"] = prompt
    if raw_acc := parsed.get("a"):
        fields["account_key"] = await resolve_account_key(app, raw_acc)
        if getattr(app, "_last_resolve_ambiguous", False):
            return
    if parsed.get("m"):
        fields["model"] = parsed.get("m")
    if parsed.get("e"):
        fields["effort"] = parsed.get("e")
    should_set_chat, resolved_chat = _resolve_schedule_chat(parsed, pane, is_edit=True)
    if should_set_chat:
        fields["chat_id"] = resolved_chat
    if parsed.get("ms") in {"skip", "run_once"}:
        fields["misfire_policy"] = parsed.get("ms")
    if parsed.get("n"):
        fields["notify"] = parsed.get("n", "on").lower() != "off"
    if not fields:
        app.notify_toast(app.lang.t("schedule_edit_usage"))
        return
    try:
        updated = await app.backend.schedules.update(target.id, **fields)
    except Exception as exc:
        app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
        return
    app.notify_toast(app.lang.t("toast_schedule_updated", name=updated.name))
    await _refresh_open_schedules_card(app, pane)


async def _set_schedule_enabled(
    app: SiopeApp, pane: PaneState, args: list[str], *, enabled: bool
) -> None:
    cmd = "/schedule-enable" if enabled else "/schedule-disable"
    if not args:
        app.notify_toast(f"Usage: {cmd} <title>")
        return
    query = " ".join(args)
    try:
        items = await app.backend.schedules.list()
        target = _find_schedule_by_title_or_id(items, query)
        if target is None:
            app.notify_toast(app.lang.t("toast_schedule_not_found", name=query))
            return
        updated = await app.backend.schedules.set_enabled(target.id, enabled)
    except Exception as exc:
        app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
        return
    toast_key = "toast_schedule_enabled" if enabled else "toast_schedule_disabled"
    app.notify_toast(app.lang.t(toast_key, name=updated.name))
    await _refresh_open_schedules_card(app, pane)


async def _h_schedule_enable(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    await _set_schedule_enabled(app, pane, args, enabled=True)


async def _h_schedule_disable(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    await _set_schedule_enabled(app, pane, args, enabled=False)


async def _h_schedule_delete(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast('Usage: /schedule-delete "<title>" ["<title2>" ...]')
        return
    queries = parse_multi_delete_queries(app, cmd, args)
    if not queries:
        return
    try:
        items = await app.backend.schedules.list()
    except Exception as exc:
        app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
        return
    seen_ids: set[str] = set()
    targets: list[Any] = []
    not_found: list[str] = []
    ambiguous = False
    for q in queries:
        ql = q.lower()
        exact = [s for s in items if s.id.lower() == ql]
        matches = exact or [s for s in items if s.name.lower() == ql]
        if not matches:
            sub = [s for s in items if ql in s.name.lower()]
            matches = sub
        if not matches:
            not_found.append(q)
            continue
        if len(matches) > 1:
            ambiguous = True
        for s in matches:
            if s.id not in seen_ids:
                seen_ids.add(s.id)
                targets.append(s)

    async def _delete_one(s: Any) -> bool:
        await app.backend.schedules.delete(s.id)
        return True

    async def _on_done(_deleted: int, _failed: list[str]) -> None:
        await _refresh_open_schedules_card(app, pane)

    await confirm_and_run_deletes(
        app,
        targets,
        not_found=not_found,
        ambiguous=ambiguous,
        force_confirm=False,
        label_fn=lambda s: str(s.name or s.id),
        delete_one=_delete_one,
        on_done=_on_done,
    )


async def _h_schedule_missed(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        try:
            settings = await app.backend.settings.get()
        except Exception as exc:
            app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
            return
        app.notify_toast(f"Missed policy: {settings.default_misfire_policy} (skip | run_once)")
        return
    val = args[0].strip().lower()
    if val not in {"skip", "run_once"}:
        app.notify_toast("Usage: /schedule-missed <skip|run_once>")
        return
    try:
        await app.backend.settings.update(default_misfire_policy=val)
    except Exception as exc:
        app.notify_toast(app.lang.t("toast_schedule_error", error=str(exc)))
        return
    app.notify_toast(app.lang.t("toast_schedule_missed_set", value=val))
    await _refresh_open_schedules_card(app, pane)


async def _h_backend_autostart(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        try:
            settings = await app.backend.settings.get()
        except Exception as exc:
            app.notify_toast(f"Backend error: {exc}")
            return
        state = "on" if settings.daemon_start_on_boot else "off"
        app.notify_toast(f"Backend autostart: {state} (/backend-autostart on|off)")
        return
    val = args[0].strip().lower()
    if val not in {"on", "off", "enable", "disable"}:
        app.notify_toast("Usage: /backend-autostart <on|off>")
        return
    enable = val in {"on", "enable"}
    try:
        await app.backend.set_autostart(enable)
        app.tui_config.daemon_autostart_prompted = True
        app.save_tui_config()
    except Exception as exc:
        app.notify_toast(f"Backend error: {exc}")
        return
    app.notify_toast(
        app.lang.t("toast_autostart_enabled" if enable else "toast_autostart_kept_off")
    )


SCHEDULE_HANDLERS = {
    "schedule": _h_schedule_list,
    "schedule-list": _h_schedule_list,
    "schedule-add": _h_schedule_add,
    "schedule-edit": _h_schedule_edit,
    "schedule-enable": _h_schedule_enable,
    "schedule-disable": _h_schedule_disable,
    "schedule-delete": _h_schedule_delete,
    "schedule-missed": _h_schedule_missed,
    "backend-autostart": _h_backend_autostart,
}
