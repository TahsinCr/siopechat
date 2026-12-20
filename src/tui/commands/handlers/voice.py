"""Slash-command handlers for `/voice`, `/voice-provider`, `/voice-lang`, and `/voice-file`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...audio import (
    VOICE_ACCOUNT_KEY,
    VOICE_LANGUAGE_KEY,
    VoiceRoutingError,
    get_voice_account_setting,
    get_voice_language_setting,
    match_voice_account,
    normalize_voice_language,
)
from ...state import PaneState
from ..flags import parse_flags_for_command
from ._shared import CommandHandler

if TYPE_CHECKING:
    from ...app import SiopeApp


async def _h_voice(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command("voice", args)
    lang_override = parsed.get("lang")
    account_override = parsed.positional[0] if parsed.positional else None
    app._spawn_bg(
        app.voice.toggle(account_override=account_override, language_override=lang_override)
    )


async def _h_voice_provider(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    cfg = await app.backend.settings.get()
    current_key = get_voice_account_setting(cfg.extra)
    accounts = await app.completion_cache.get_accounts(app.backend)

    if not args:
        if current_key is None:
            app.notify_toast(app.lang.t("voice_provider_current_auto"))
            return
        matched = next((a for a in accounts if a.key == current_key), None)
        prov = matched.provider if matched is not None else current_key.split(":", 1)[0]
        app.notify_toast(
            app.lang.t("voice_provider_current_fixed", account=current_key, provider=prov)
        )
        return

    target = args[0].strip()
    extra = dict(cfg.extra)
    if target.lower() in {"auto", "default", "none"}:
        extra[VOICE_ACCOUNT_KEY] = None
        await app.backend.settings.update(extra=extra)
        app.notify_toast(app.lang.t("voice_provider_set_auto"))
        return

    try:
        acc = match_voice_account(accounts, target, focused_account_key=pane.account_key)
    except VoiceRoutingError as exc:
        app.notify_toast(app.lang.t(exc.msg_key, **exc.msg_kwargs))
        return

    extra[VOICE_ACCOUNT_KEY] = acc.key
    await app.backend.settings.update(extra=extra)
    app.notify_toast(app.lang.t("voice_provider_set_fixed", account=acc.key, provider=acc.provider))


async def _h_voice_lang(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    cfg = await app.backend.settings.get()
    current_lang = get_voice_language_setting(cfg.extra)

    if not args:
        if current_lang is None:
            app.notify_toast(app.lang.t("voice_lang_current_auto"))
        else:
            app.notify_toast(app.lang.t("voice_lang_current_fixed", lang=current_lang))
        return

    normalized = normalize_voice_language(args[0])
    extra = dict(cfg.extra)
    extra[VOICE_LANGUAGE_KEY] = normalized
    await app.backend.settings.update(extra=extra)
    if normalized is None:
        app.notify_toast(app.lang.t("voice_lang_set_auto"))
    else:
        app.notify_toast(app.lang.t("voice_lang_set_fixed", lang=normalized))


async def _h_voice_file(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    parsed = parse_flags_for_command("voice-file", args)
    if not parsed.positional:
        app.notify_toast(app.lang.t("voice_file_usage"))
        return
    path_str = parsed.positional[0]
    account_override = parsed.positional[1] if len(parsed.positional) > 1 else None
    lang_override = parsed.get("lang")
    app._spawn_bg(
        app.voice.transcribe_file(
            path_str, account_override=account_override, language_override=lang_override
        )
    )


VOICE_HANDLERS: dict[str, CommandHandler] = {
    "voice": _h_voice,
    "voice-provider": _h_voice_provider,
    "voice-lang": _h_voice_lang,
    "voice-file": _h_voice_file,
}

__all__ = ["VOICE_HANDLERS"]
