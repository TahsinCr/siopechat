"""Interactive dictation & file transcription controller (`app.voice`)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections import deque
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
        self._session_task: asyncio.Task[Any] | None = None
        self._file_task: asyncio.Task[Any] | None = None
        self._meter = AudioLevelMeter(width=14)
        self._started_at: float = 0.0
        self._max_duration_seconds: float | None = None
        self._partial_text: str = ""
        self._finishing_guard = False
        self._limits_cache: dict[str, Any] = {}

    async def _get_limits(self, account_key: str, provider: str) -> Any:
        cached = self._limits_cache.get(provider)
        if cached is not None:
            return cached
        limits = await self.app.backend.audio.get_limits(account_key)
        self._limits_cache[provider] = limits
        return limits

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

    @staticmethod
    def _signal_stop_capture(capture: AudioCaptureBackend | None) -> None:
        if capture is None:
            return
        signal_stop = getattr(capture, "signal_stop", None)
        if callable(signal_stop):
            with contextlib.suppress(Exception):
                signal_stop()

    @staticmethod
    async def _stop_capture_safe(capture: AudioCaptureBackend | None) -> None:
        if capture is not None:
            with contextlib.suppress(Exception):
                await capture.stop()

    def _start_events_if_ready(self, session: ManagedAudioSession) -> None:
        if (
            self._session is session
            and self._events_task is None
            and self._state in {"starting", "recording", "transcribing"}
        ):
            self._events_task = asyncio.create_task(self._pump_events(session))

    async def _fail_from_events(self, session: ManagedAudioSession, exc: Exception) -> None:
        if self._session is session and self._state in {"starting", "recording"}:
            await self.cancel(silent=True)
            self._notify_exception(exc)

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
            limits = await self._get_limits(target.account_key, target.provider)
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
            self._session = session

            # Start microphone capture and provider session handshake in parallel.
            # Transition to "recording" immediately once the mic is open (~15 ms) and
            # buffer initial PCM chunks in a pre-roll queue until the session finishes opening.
            session_task = asyncio.create_task(session.__aenter__())
            self._session_task = session_task
            session_task.add_done_callback(
                lambda task: (
                    self._start_events_if_ready(session)
                    if not task.cancelled() and task.exception() is None
                    else None
                )
            )
            await capture.start()
        except asyncio.CancelledError:
            await self.cancel(silent=True)
            raise
        except Exception as exc:
            await self.cancel(silent=True)
            self._notify_exception(exc)
            return

        self._state = "recording"
        self._started_at = time.monotonic()
        self._pump_task = asyncio.create_task(self._pump_audio(session_task, capture, session))
        app._sync_chrome_only()

    async def _pump_audio(
        self,
        session_task: asyncio.Task[Any],
        capture: AudioCaptureBackend,
        session: ManagedAudioSession,
    ) -> None:
        pre_roll: deque[bytes] = deque(maxlen=200)
        session_ready = False

        async def _ensure_session() -> bool:
            nonlocal session_ready
            if session_ready:
                return True
            if not session_task.done():
                return False
            await session_task
            session_ready = True
            self._start_events_if_ready(session)
            while pre_roll:
                await session.send(pre_roll.popleft())
            return True

        try:
            async for chunk in capture.chunks():
                if self._session is not session or self._state not in {"recording", "transcribing"}:
                    break
                self._meter.push(chunk)
                if await _ensure_session():
                    await session.send(chunk)
                else:
                    pre_roll.append(chunk)
                if (
                    self._state == "recording"
                    and self._max_duration_seconds is not None
                    and not self._finishing_guard
                    and (time.monotonic() - self._started_at) >= self._max_duration_seconds
                ):
                    self._finishing_guard = True
                    self.app.notify_toast(self.app.lang.t("voice_limit_reached"))
                    self.app._spawn_bg(self.finish())
                    break

            # Flush any buffered pre-roll chunks after capture stops (e.g. quick Enter press).
            if self._session is session and self._state in {"recording", "transcribing"}:
                if not session_ready:
                    await session_task
                    session_ready = True
                    self._start_events_if_ready(session)
                while pre_roll:
                    await session.send(pre_roll.popleft())
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._session is session and self._state in {"recording", "transcribing"}:
                await self.cancel(silent=True)
                self._notify_exception(exc)

    async def _pump_events(self, session: ManagedAudioSession) -> None:
        try:
            async for ev in session.events():
                if self._session is not session or self._state == "idle":
                    break
                if ev.text and ev.text != self._partial_text:
                    self._partial_text = ev.text
                    self.app._sync_chrome_only()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._session is session and self._state in {"starting", "recording"}:
                self.app._spawn_bg(self._fail_from_events(session, exc))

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
        self._signal_stop_capture(capture)

        # Start driver/thread teardown immediately in parallel with draining and finalizing.
        stop_task = asyncio.create_task(self._stop_capture_safe(capture))

        session_task = self._session_task
        self._session_task = None
        if session_task is not None and not session_task.done():
            try:
                await session_task
            except Exception as exc:
                await stop_task
                self._session = None
                self._reset_state()
                self._notify_exception(exc)
                return

        pump = self._pump_task
        self._pump_task = None
        if pump is not None and not pump.done():
            try:
                await asyncio.wait_for(pump, timeout=2.0)
            except (asyncio.TimeoutError, Exception):
                pump.cancel()
                with contextlib.suppress(Exception):
                    await pump

        session = self._session
        result = None
        error: Exception | None = None

        async def _finish_session() -> Any:
            if session is None:
                return None
            return await session.finish()

        finish_task = asyncio.create_task(_finish_session())
        try:
            res_pair = await asyncio.gather(finish_task, stop_task, return_exceptions=True)
            if isinstance(res_pair[0], asyncio.CancelledError):
                await self.cancel(silent=True)
                raise res_pair[0]
            if isinstance(res_pair[0], Exception):
                error = res_pair[0]
            else:
                result = res_pair[0]
        except asyncio.CancelledError:
            await stop_task
            await self.cancel(silent=True)
            raise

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
        session_task = self._session_task
        self._session_task = None
        file_task = self._file_task
        self._file_task = None
        session = self._session
        self._session = None

        self._signal_stop_capture(capture)
        for task in (pump, events_task, session_task, file_task):
            if task is not None and not task.done():
                task.cancel()

        async def _cancel_sess() -> None:
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.cancel()
                with contextlib.suppress(Exception):
                    await session.__aexit__(None, None, None)

        cleanup_coros: list[Any] = [self._stop_capture_safe(capture), _cancel_sess()]
        for task in (pump, events_task, session_task, file_task):
            if task is not None and not task.done():
                cleanup_coros.append(task)
        await asyncio.gather(*cleanup_coros, return_exceptions=True)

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
            limits = await self._get_limits(target.account_key, target.provider)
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
