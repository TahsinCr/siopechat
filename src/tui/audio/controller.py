"""Interactive dictation & file transcription controller (`app.voice`)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from siopechat_backend import (
    AccountAuthError,
    AudioError,
    AudioFormat,
    ManagedAudioSession,
    UnsupportedFeatureError,
    ValidationError,
)

from .capture import (
    TARGET_CHANNELS,
    TARGET_SAMPLE_RATE,
    AudioCaptureBackend,
    AudioLevelMeter,
    MicCaptureError,
    create_capture,
)
from .routing import (
    VoiceResolution,
    VoiceRoutingError,
    get_voice_account_setting,
    get_voice_language_setting,
    resolve_voice_target,
)

if TYPE_CHECKING:
    from ..app import SiopeApp

VoiceState = Literal["idle", "starting", "recording", "transcribing"]


@dataclass(frozen=True, slots=True)
class VoiceSnapshot:
    """Immutable view snapshot consumed by StreamingBarWidget for waveform & progress rendering."""

    state: VoiceState
    provider: str = ""
    account_key: str = ""
    account_label: str = ""
    is_auto_account: bool = True
    language: str | None = None
    elapsed_seconds: float = 0.0
    max_duration_seconds: float | None = None
    bars: tuple[tuple[float, float], ...] = ()
    partial_text: str = ""
    mode: Literal["mic", "file"] = "mic"


class VoiceController:
    """Coordinates mic capture, backend ManagedAudioSession streaming, and cursor insertion."""

    def __init__(
        self,
        app: SiopeApp,
        *,
        capture_factory: Callable[[], AudioCaptureBackend] | None = None,
    ) -> None:
        self.app = app
        self._capture_factory = capture_factory or create_capture
        self._state: VoiceState = "idle"
        self._mode: Literal["mic", "file"] = "mic"
        self._resolution: VoiceResolution | None = None
        self._capture: AudioCaptureBackend | None = None
        self._session: ManagedAudioSession | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._events_task: asyncio.Task[None] | None = None
        self._file_task: asyncio.Task[Any] | None = None
        self._meter = AudioLevelMeter(width=14)
        self._started_at: float = 0.0
        self._max_duration_seconds: float | None = None
        self._partial_text: str = ""
        self._finishing_guard = False

    @property
    def state(self) -> VoiceState:
        return self._state

    @property
    def is_active(self) -> bool:
        return self._state != "idle"

    @property
    def is_recording(self) -> bool:
        return self._state in {"starting", "recording"}

    @property
    def is_transcribing(self) -> bool:
        return self._state == "transcribing"

    def tick_meter(self) -> None:
        if self._state == "recording":
            self._meter.decay()

    def snapshot(self) -> VoiceSnapshot:
        if self._state == "idle" or self._resolution is None:
            return VoiceSnapshot(state="idle")
        elapsed = max(0.0, time.monotonic() - self._started_at) if self._started_at > 0 else 0.0
        return VoiceSnapshot(
            state=self._state,
            provider=self._resolution.provider,
            account_key=self._resolution.account_key,
            account_label=self._resolution.label,
            is_auto_account=self._resolution.is_auto_account,
            language=self._resolution.language,
            elapsed_seconds=elapsed,
            max_duration_seconds=self._max_duration_seconds,
            bars=self._meter.snapshot(),
            partial_text=self._partial_text,
            mode=self._mode,
        )

    def _notify_exception(self, exc: Exception) -> None:
        app = self.app
        if isinstance(exc, VoiceRoutingError):
            app.notify_toast(app.lang.t(exc.msg_key, **exc.msg_kwargs))
            return
        if isinstance(exc, MicCaptureError):
            app.notify_toast(app.lang.t("voice_mic_error", error=str(exc)))
            return
        if isinstance(exc, AccountAuthError):
            app.notify_toast(app.lang.t("toast_account_paused"))
            return
        if isinstance(exc, AudioError) and exc.code == "rate_limited":
            if exc.retry_after is not None and exc.retry_after > 0:
                app.notify_toast(
                    app.lang.t("toast_rate_limited_retry", seconds=int(exc.retry_after))
                )
            else:
                app.notify_toast(app.lang.t("toast_rate_limited"))
            return
        if isinstance(exc, (AudioError, UnsupportedFeatureError, ValidationError)):
            app.notify_toast(app.lang.t("voice_error", error=str(exc)))
            return
        app.notify_toast(app.lang.t("voice_error", error=str(exc)))

    async def _resolve_target(
        self, *, account_override: str | None = None, language_override: str | None = None
    ) -> VoiceResolution:
        app = self.app
        pane = app.workspace.focused
        accounts = await app.completion_cache.get_accounts(app.backend)
        cfg = app.backend.settings.get()
        return resolve_voice_target(
            accounts,
            focused_account_key=pane.account_key,
            focused_chat_id=pane.chat_id,
            default_account_key=cfg.default_account_key,
            configured_account_key=get_voice_account_setting(cfg.extra),
            configured_language=get_voice_language_setting(cfg.extra),
            override_account=account_override,
            override_language=language_override,
        )

    async def toggle(
        self,
        *,
        account_override: str | None = None,
        language_override: str | None = None,
    ) -> None:
        if self.is_recording:
            await self.finish()
            return
        if self.is_transcribing:
            return
        await self.start(account_override=account_override, language_override=language_override)

    async def start(
        self,
        *,
        account_override: str | None = None,
        language_override: str | None = None,
    ) -> None:
        if self._state != "idle":
            return
        app = self.app
        try:
            target = await self._resolve_target(
                account_override=account_override, language_override=language_override
            )
        except Exception as exc:
            self._notify_exception(exc)
            return

        self._mode = "mic"
        self._resolution = target
        self._meter = AudioLevelMeter(width=14)
        self._partial_text = ""
        self._started_at = time.monotonic()
        self._max_duration_seconds = None
        self._finishing_guard = False
        self._state = "starting"
        app._sync_chrome_only()

        try:
            limits = await app.backend.audio.get_limits(target.account_key)
            self._max_duration_seconds = limits.max_duration_seconds
            eff_lang = target.language if limits.supports_language_hint else None
            if eff_lang != target.language:
                target = VoiceResolution(
                    account_key=target.account_key,
                    provider=target.provider,
                    label=target.label,
                    chat_id=target.chat_id,
                    language=eff_lang,
                    is_auto_account=target.is_auto_account,
                    is_auto_language=target.is_auto_language,
                )
                self._resolution = target

            capture = self._capture_factory()
            await capture.start()
            self._capture = capture

            session = app.backend.audio.session(
                target.account_key,
                language=eff_lang,
                format=AudioFormat.PCM16,
                sample_rate=TARGET_SAMPLE_RATE,
                channels=TARGET_CHANNELS,
                chat_id=target.chat_id,
                replace_active=True,
            )
            await session.__aenter__()
            self._session = session
        except asyncio.CancelledError:
            await self.cancel(silent=True)
            raise
        except Exception as exc:
            await self.cancel(silent=True)
            self._notify_exception(exc)
            return

        self._state = "recording"
        self._started_at = time.monotonic()
        self._pump_task = asyncio.create_task(self._pump_audio())
        self._events_task = asyncio.create_task(self._pump_events())
        app._sync_chrome_only()

    async def _pump_audio(self) -> None:
        capture = self._capture
        session = self._session
        if capture is None or session is None:
            return
        try:
            async for chunk in capture.chunks():
                if self._state != "recording" or self._session is not session:
                    break
                self._meter.push(chunk)
                await session.send(chunk)
                if (
                    self._max_duration_seconds is not None
                    and not self._finishing_guard
                    and (time.monotonic() - self._started_at) >= self._max_duration_seconds
                ):
                    self._finishing_guard = True
                    self.app.notify_toast(self.app.lang.t("voice_limit_reached"))
                    self.app._spawn_bg(self.finish())
                    break
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._state == "recording":
                await self.cancel(silent=True)
                self._notify_exception(exc)

    async def _pump_events(self) -> None:
        session = self._session
        if session is None:
            return
        try:
            async for ev in session.events():
                if self._session is not session or self._state == "idle":
                    break
                if ev.text:
                    self._partial_text = ev.text
        except asyncio.CancelledError:
            return
        except Exception:
            return

    def _insert_transcript(self, text: str, *, provider: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            self.app.notify_toast(self.app.lang.t("voice_empty"))
            return
        self.app.composer.focus()
        self.app.composer.insert_at_cursor(cleaned)
        self.app.notify_toast(
            self.app.lang.t("voice_inserted", count=len(cleaned), provider=provider)
        )

    async def finish(self) -> None:
        if not self.is_recording:
            return
        app = self.app
        target = self._resolution
        self._state = "transcribing"
        app._sync_chrome_only()

        capture = self._capture
        self._capture = None
        if capture is not None:
            with contextlib.suppress(Exception):
                await capture.stop()

        pump = self._pump_task
        self._pump_task = None
        if pump is not None and not pump.done():
            try:
                await asyncio.wait_for(pump, timeout=1.0)
            except (asyncio.TimeoutError, Exception):
                pump.cancel()
                with contextlib.suppress(Exception):
                    await pump

        session = self._session
        result = None
        error: Exception | None = None
        if session is not None:
            try:
                result = await session.finish()
            except asyncio.CancelledError:
                await self.cancel(silent=True)
                raise
            except Exception as exc:
                error = exc

        events_task = self._events_task
        self._events_task = None
        if events_task is not None and not events_task.done():
            events_task.cancel()
            with contextlib.suppress(Exception):
                await events_task

        self._session = None
        if session is not None:
            with contextlib.suppress(Exception):
                await session.__aexit__(None, None, None)

        self._reset_state()
        if error is not None:
            self._notify_exception(error)
        elif result is not None:
            prov = result.provider or (target.provider if target else "")
            self._insert_transcript(result.text, provider=prov)

    def _reset_state(self) -> None:
        self._state = "idle"
        self._resolution = None
        self._partial_text = ""
        self._max_duration_seconds = None
        self._started_at = 0.0
        self._finishing_guard = False
        self.app._sync_chrome_only()

    async def cancel(self, *, silent: bool = False) -> None:
        capture = self._capture
        self._capture = None
        pump = self._pump_task
        self._pump_task = None
        events_task = self._events_task
        self._events_task = None
        file_task = self._file_task
        self._file_task = None
        session = self._session
        self._session = None

        if capture is not None:
            with contextlib.suppress(Exception):
                await capture.stop()
        for task in (pump, events_task, file_task):
            if task is not None and not task.done():
                task.cancel()
        for task in (pump, events_task, file_task):
            if task is not None and not task.done():
                with contextlib.suppress(Exception):
                    await task
        if session is not None:
            with contextlib.suppress(Exception):
                await session.cancel()
            with contextlib.suppress(Exception):
                await session.__aexit__(None, None, None)

        was_active = self._state != "idle"
        self._reset_state()
        if was_active and not silent:
            self.app.notify_toast(self.app.lang.t("voice_cancelled"))

    async def transcribe_file(
        self,
        path_str: str,
        *,
        account_override: str | None = None,
        language_override: str | None = None,
    ) -> None:
        if self._state != "idle":
            return
        app = self.app
        path = Path(os.path.expanduser(path_str.strip()))
        if not path.is_file():
            app.notify_toast(app.lang.t("voice_file_not_found", path=path_str))
            return
        try:
            target = await self._resolve_target(
                account_override=account_override, language_override=language_override
            )
        except Exception as exc:
            self._notify_exception(exc)
            return

        self._mode = "file"
        self._resolution = target
        self._started_at = time.monotonic()
        self._partial_text = path.name
        self._max_duration_seconds = None
        self._state = "transcribing"
        app._sync_chrome_only()

        async def _run() -> Any:
            limits = await app.backend.audio.get_limits(target.account_key)
            eff_lang = target.language if limits.supports_language_hint else None
            await app.backend.audio.validate(target.account_key, path)
            return await app.backend.audio.transcribe(
                target.account_key,
                path,
                language=eff_lang,
                chat_id=target.chat_id,
            )

        task = asyncio.create_task(_run())
        self._file_task = task
        try:
            result = await task
        except asyncio.CancelledError:
            self._file_task = None
            self._reset_state()
            return
        except Exception as exc:
            self._file_task = None
            self._reset_state()
            self._notify_exception(exc)
            return

        self._file_task = None
        self._reset_state()
        self._insert_transcript(result.text, provider=result.provider or target.provider)

    async def shutdown(self) -> None:
        await self.cancel(silent=True)


__all__ = ["VoiceController", "VoiceSnapshot", "VoiceState"]
