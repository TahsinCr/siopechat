"""STT account & language settings persistence and active-pane/fixed routing."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from siopechat_backend import AccountInfo

VOICE_ACCOUNT_KEY = "voice_account_key"
VOICE_LANGUAGE_KEY = "voice_language"


class VoiceRoutingError(RuntimeError):
    """Localized error raised when STT account or language routing cannot resolve a target."""

    def __init__(self, msg_key: str, **msg_kwargs: Any) -> None:
        RuntimeError.__init__(self, msg_key)
        self.msg_key = msg_key
        self.msg_kwargs = msg_kwargs


@dataclass(frozen=True, slots=True)
class VoiceResolution:
    """Resolved target account, optional chat context, and language hint for transcription."""

    account_key: str
    provider: str
    label: str
    chat_id: str | None
    language: str | None
    is_auto_account: bool
    is_auto_language: bool


def get_voice_account_setting(extra: Mapping[str, Any] | None) -> str | None:
    """Read `voice_account_key` from `AppSettings.extra` (`None` means auto)."""
    if not extra:
        return None
    raw = extra.get(VOICE_ACCOUNT_KEY)
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.lower() in {"auto", "default", "none"}:
        return None
    return text


def get_voice_language_setting(extra: Mapping[str, Any] | None) -> str | None:
    """Read `voice_language` from `AppSettings.extra` (`None` means auto)."""
    if not extra:
        return None
    raw = extra.get(VOICE_LANGUAGE_KEY)
    if raw is None:
        return None
    return normalize_voice_language(str(raw))


def normalize_voice_language(raw: str) -> str | None:
    """Normalize a `/voice-lang` or `-lang:` value (`auto`/`default`/`none` -> `None`)."""
    cleaned = raw.strip().replace("_", "-").lower()
    if not cleaned or cleaned in {"auto", "default", "none"}:
        return None
    return cleaned


def eligible_voice_accounts(accounts: Sequence[AccountInfo]) -> tuple[AccountInfo, ...]:
    """Return enabled accounts whose provider supports speech-to-text transcription."""
    return tuple(
        acc
        for acc in accounts
        if acc.enabled and (not acc.capabilities or "transcribe" in acc.capabilities)
    )


def match_voice_account(
    accounts: Sequence[AccountInfo],
    target: str,
    *,
    focused_account_key: str | None = None,
) -> AccountInfo:
    """Match an STT-capable enabled account by exact key, label, or provider name."""
    pool = eligible_voice_accounts(accounts)
    if not pool:
        raise VoiceRoutingError("voice_no_account")

    query = target.strip()
    q_low = query.lower()

    # 1. Exact account key match (e.g., chatgpt:personal)
    for acc in pool:
        if acc.key == query or acc.key.lower() == q_low:
            return acc

    # 2. Exact label match
    label_matches = [acc for acc in pool if (acc.label or "").strip().lower() == q_low]
    if len(label_matches) == 1:
        return label_matches[0]
    if len(label_matches) > 1:
        if focused_account_key:
            for acc in label_matches:
                if acc.key == focused_account_key:
                    return acc
        raise VoiceRoutingError(
            "voice_account_ambiguous",
            target=query,
            matches=", ".join(acc.key for acc in label_matches),
        )

    # 3. Provider name match (e.g., chatgpt, gemini, claude, grok)
    prov_matches = [acc for acc in pool if acc.provider.strip().lower() == q_low]
    if len(prov_matches) == 1:
        return prov_matches[0]
    if len(prov_matches) > 1:
        if focused_account_key:
            for acc in prov_matches:
                if acc.key == focused_account_key:
                    return acc
        raise VoiceRoutingError(
            "voice_account_ambiguous",
            target=query,
            matches=", ".join(acc.key for acc in prov_matches),
        )

    raise VoiceRoutingError("voice_account_not_found", target=query)


def resolve_voice_target(
    accounts: Sequence[AccountInfo],
    *,
    focused_account_key: str | None,
    focused_chat_id: str | None,
    default_account_key: str | None,
    configured_account_key: str | None,
    configured_language: str | None,
    override_account: str | None = None,
    override_language: str | None = None,
) -> VoiceResolution:
    """Resolve STT account, optional `chat_id` context, and language hint cleanly."""
    pool = eligible_voice_accounts(accounts)
    if not pool:
        raise VoiceRoutingError("voice_no_account")

    chosen: AccountInfo | None = None
    is_auto_account = False

    if override_account and override_account.strip().lower() != "auto":
        chosen = match_voice_account(
            pool, override_account, focused_account_key=focused_account_key
        )
    elif configured_account_key and (not override_account):
        chosen = match_voice_account(
            pool, configured_account_key, focused_account_key=focused_account_key
        )
    else:
        is_auto_account = True
        by_key = {acc.key: acc for acc in pool}
        if focused_account_key and focused_account_key in by_key:
            chosen = by_key[focused_account_key]
        elif default_account_key and default_account_key in by_key:
            chosen = by_key[default_account_key]
        else:
            chosen = pool[0]

    # Never forward another account's chat_id to backend.audio (enforced by chat ownership guard).
    effective_chat_id = (
        focused_chat_id if (focused_chat_id and chosen.key == focused_account_key) else None
    )

    if override_language is not None:
        eff_lang = normalize_voice_language(override_language)
        is_auto_lang = eff_lang is None
    else:
        eff_lang = normalize_voice_language(configured_language) if configured_language else None
        is_auto_lang = eff_lang is None

    return VoiceResolution(
        account_key=chosen.key,
        provider=chosen.provider,
        label=chosen.label or chosen.provider,
        chat_id=effective_chat_id,
        language=eff_lang,
        is_auto_account=is_auto_account,
        is_auto_language=is_auto_lang,
    )


__all__ = [
    "VOICE_ACCOUNT_KEY",
    "VOICE_LANGUAGE_KEY",
    "VoiceResolution",
    "VoiceRoutingError",
    "eligible_voice_accounts",
    "get_voice_account_setting",
    "get_voice_language_setting",
    "match_voice_account",
    "normalize_voice_language",
    "resolve_voice_target",
]
