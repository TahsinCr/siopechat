"""Interactive dictation & file transcription controller (`app.voice`)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from siopechat_backend import (
    AccountAuthError,
    AudioError,
    ManagedAudioSession,
    RateLimitedError,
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
    VOICE_ACCOUNT_KEY,
    VOICE_LANGUAGE_KEY,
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
        self._capture_task: asyncio.Task[None] | None = None
        self._session: ManagedAudioSession | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._events_task: asyncio.Task[None] | None = None
        self._session_task: asyncio.Task[Any] | None = None
        self._file_task: asyncio.Task[Any] | None = None
        self._finish_task: asyncio.Task[Any] | None = None
        self._startup_complete = asyncio.Event()
        self._cancel_lock = asyncio.Lock()
        self._revision = 0
        self._meter = AudioLevelMeter(width=14)
        self._started_at: float = 0.0
        self._max_duration_seconds: float | None = None
        self._partial_text: str = ""
        self._final_text: str | None = None
        self._stream_error: Exception | None = None
        self._finishing_guard = False
        self._limits_cache: dict[str, Any] = {}

    async def _get_limits(self, account_key: str) -> Any:
        cached = self._limits_cache.get(account_key)
        if cached is not None:
            return cached
        limits = await self.app.backend.audio.get_limits(account_key)
        self._limits_cache[account_key] = limits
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
        if isinstance(exc, RateLimitedError) or (
            isinstance(exc, AudioError) and exc.code == "rate_limited"
        ):
            retry_after = getattr(exc, "retry_after", None)
            if retry_after is not None and retry_after > 0:
                app.notify_toast(
                    app.lang.t("toast_rate_limited_retry", seconds=max(1, int(round(retry_after))))
                )
            else:
                app.notify_toast(app.lang.t("toast_rate_limited"))
            return
        app.notify_toast(app.lang.t("voice_error", error=str(exc)))

    async def _resolve_target(
        self, *, account_override: str | None = None, language_override: str | None = None
    ) -> VoiceResolution:
        app = self.app
        pane = app.workspace.focused
        accounts = await app.completion_cache.get_accounts(app.backend)
        cfg = await app.backend.settings.get()
        extra = cfg.extra or {}
        configured_account = (
            get_voice_account_setting(extra)
            if VOICE_ACCOUNT_KEY in extra
            else get_voice_account_setting({VOICE_ACCOUNT_KEY: app.tui_config.voice_account_key})
        )
        configured_lang = (
            get_voice_language_setting(extra)
            if VOICE_LANGUAGE_KEY in extra
            else get_voice_language_setting({VOICE_LANGUAGE_KEY: app.tui_config.voice_language})
        )
        return resolve_voice_target(
            accounts,
            focused_account_key=pane.account_key,
            focused_chat_id=pane.chat_id,
            default_account_key=cfg.default_account_key,
            configured_account_key=configured_account,
            configured_language=configured_lang,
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

    async def _fail_from_events(
        self, session: ManagedAudioSession | None, exc: Exception, *, revision: int | None = None
    ) -> None:
        if revision is not None and revision != self._revision:
            return
        if (session is None or self._session is session) and self._state in {
            "starting",
            "recording",
        }:
            await self.cancel(silent=True)
            self._notify_exception(exc)

    @staticmethod
    async def _discard_orphan_session(session: ManagedAudioSession) -> None:
        with contextlib.suppress(Exception):
            await session.cancel()
        with contextlib.suppress(Exception):
            await session.__aexit__(None, None, None)

    async def start(
        self,
        *,
        account_override: str | None = None,
        language_override: str | None = None,
    ) -> None:
        if self._state != "idle":
            return
        app = self.app
        self._mode = "mic"
        self._state = "starting"
        self._final_text = None
        self._stream_error = None
        self._revision += 1
        revision = self._revision
        ready = self._startup_complete = asyncio.Event()

        try:
            target = await self._resolve_target(
                account_override=account_override, language_override=language_override
            )
            if revision != self._revision:
                return
            self._resolution = target
            app._sync_chrome_only()
            limits = await self._get_limits(target.account_key)
            if revision != self._revision:
                return
            self._max_duration_seconds = limits.max_duration_seconds
            eff_lang = target.language if limits.supports_language_hint else None
            self._resolution = replace(target, language=eff_lang)

            capture = self._capture_factory()
            self._capture = capture

            # Start microphone capture immediately in parallel with opening the backend
            # audio session so speech during the provider handshake is never dropped.
            capture_task = self._capture_task = asyncio.create_task(capture.start())

            async def _open_session() -> ManagedAudioSession | None:
                sess = await app.backend.audio.session(
                    target.account_key,
                    sample_rate_hz=TARGET_SAMPLE_RATE,
                    channels=TARGET_CHANNELS,
                    language=eff_lang,
                )
                if revision != self._revision:
                    await self._discard_orphan_session(sess)
                    return None
                self._session = sess
                entered = await sess.__aenter__()
                if revision != self._revision:
                    await self._discard_orphan_session(entered)
                    return None
                return entered

            session_task = asyncio.create_task(_open_session())
            self._session_task = session_task

            def session_opened(task: asyncio.Task[Any]) -> None:
                if task.cancelled() or revision != self._revision:
                    return
                error = task.exception()
                sess = self._session
                if error is None:
                    if sess is not None:
                        self._events_task = asyncio.create_task(self._pump_events(sess))
                elif isinstance(error, Exception):
                    app._spawn_bg(self._fail_from_events(sess, error, revision=revision))

            session_task.add_done_callback(session_opened)
            await asyncio.shield(capture_task)
            if revision != self._revision:
                return
            self._capture_task = None
            self._state = "recording"
            self._meter = AudioLevelMeter(width=14)
            self._started_at = time.monotonic()
            self._pump_task = asyncio.create_task(self._pump_audio(session_task, capture, None))
            app._sync_chrome_only()
        except asyncio.CancelledError:
            if revision == self._revision:
                await self.cancel(silent=True)
            raise
        except Exception as exc:
            if revision == self._revision:
                await self.cancel(silent=True)
                self._notify_exception(exc)
        finally:
            ready.set()

    async def _pump_audio(
        self,
        session_task: asyncio.Task[Any],
        capture: AudioCaptureBackend,
        session: ManagedAudioSession | None,
    ) -> None:
        pre_roll: deque[bytes] = deque(maxlen=400)
        active_session: ManagedAudioSession | None = session
        session_ready = False

        async def flush_pre_roll() -> None:
            if active_session is None or not pre_roll:
                return
            combined = b"".join(pre_roll)
            pre_roll.clear()
            await active_session.send(combined)

        try:
            async for chunk in capture.chunks():
                if self._state not in {"recording", "transcribing"}:
                    break
                if session_ready and self._session is not active_session:
                    break
                self._meter.push(chunk)
                if not session_ready and session_task.done():
                    active_session = await session_task
                    if active_session is None or self._session is not active_session:
                        break
                    session_ready = True
                    await flush_pre_roll()
                if session_ready and active_session is not None:
                    await active_session.send(chunk)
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
            if pre_roll and self._state in {"recording", "transcribing"}:
                active_session = await session_task
                if active_session is not None and self._session is active_session:
                    await flush_pre_roll()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._state in {"recording", "transcribing"} and (
                not session_ready or self._session is active_session
            ):
                await self.cancel(silent=True)
                self._notify_exception(exc)

    async def _pump_events(self, session: ManagedAudioSession) -> None:
        try:
            async for ev in session.events():
                if self._session is not session or self._state == "idle":
                    break
                if ev.kind == "error" or ev.error:
                    provider = self._resolution.provider if self._resolution else None
                    err = AudioError(
                        ev.error or ev.text or "Transcription failed", provider=provider
                    )
                    if self._state == "transcribing":
                        self._stream_error = err
                    elif self._state in {"starting", "recording"}:
                        self.app._spawn_bg(self._fail_from_events(session, err))
                    break
                if ev.is_final or ev.kind == "final":
                    self._final_text = ev.text
                    if ev.text and ev.text != self._partial_text:
                        self._partial_text = ev.text
                        self.app._sync_chrome_only()
                elif ev.text and ev.text != self._partial_text:
                    self._partial_text = ev.text
                    self.app._sync_chrome_only()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._session is session:
                if self._state == "transcribing":
                    self._stream_error = exc
                elif self._state in {"starting", "recording"}:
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
        revision = self._revision
        if self._state == "starting":
            await self._startup_complete.wait()
        if revision != self._revision or self._state != "recording":
            return

        self._state = "transcribing"
        self.app._sync_chrome_only()
        target, session = self._resolution, self._session
        capture = self._capture
        self._capture = None
        self._signal_stop_capture(capture)
        self._capture_task = asyncio.create_task(self._stop_capture_safe(capture))
        opening, pump = self._session_task, self._pump_task

        async def finalize() -> Any:
            if opening is not None:
                await asyncio.shield(opening)
            if pump is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(pump), timeout=2.0)
                except asyncio.TimeoutError:
                    pump.cancel()
                    await asyncio.gather(pump, return_exceptions=True)
            active_sess = session or self._session
            if active_sess is None:
                return None
            ret = await active_sess.finish()
            if ret is not None:
                return ret
            if self._events_task is not None:
                with contextlib.suppress(Exception, asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(self._events_task), timeout=15.0)
            return None

        task = self._finish_task = asyncio.create_task(finalize())
        result = None
        error = None
        try:
            result = await task
        except asyncio.CancelledError:
            if revision == self._revision:
                await self.cancel(silent=True)
                raise
            return
        except Exception as exc:
            error = exc

        final_text = self._final_text
        final_partial = self._partial_text
        stream_error = self._stream_error
        if error is None and stream_error is not None:
            error = stream_error
        if not await self._release(revision, cancel_session=error is not None):
            return
        provider = target.provider if target else ""
        if error is not None:
            self._notify_exception(error)
        elif result is not None:
            self._insert_transcript(result.text, provider=result.provider or provider)
        elif final_text is not None:
            self._insert_transcript(final_text, provider=provider)
        elif final_partial:
            self._insert_transcript(final_partial, provider=provider)
        else:
            self._insert_transcript("", provider=provider)

    def _reset_state(self) -> None:
        self._state = "idle"
        self._resolution = None
        self._partial_text = ""
        self._final_text = None
        self._stream_error = None
        self._max_duration_seconds = None
        self._started_at = 0.0
        self._finishing_guard = False
        self.app._sync_chrome_only()

    async def _release(self, revision: int, *, cancel_session: bool) -> bool:
        if self._state == "idle":
            return False
        # Cleanup may take longer than its caller, especially during shutdown.
        return await asyncio.shield(
            self._release_resources(
                revision, cancel_session=cancel_session, caller=asyncio.current_task()
            )
        )

    async def _release_resources(
        self, revision: int, *, cancel_session: bool, caller: asyncio.Task[Any] | None
    ) -> bool:
        async with self._cancel_lock:
            if revision != self._revision or self._state == "idle":
                return False
            self._revision += 1
            self._startup_complete.set()
            capture, capture_task = self._capture, self._capture_task
            session, self._session = self._session, None
            opening = self._session_task
            tasks = (
                self._pump_task,
                self._events_task,
                self._session_task,
                self._file_task,
                self._finish_task,
            )
            self._capture = self._capture_task = None
            self._pump_task = self._events_task = self._session_task = None
            self._file_task = self._finish_task = None

            self._signal_stop_capture(capture)
            pending = [
                task
                for task in tasks
                if task is not None and task is not caller and not task.done()
            ]
            for task in pending:
                task.cancel()

            async def stop_capture() -> None:
                if capture_task is not None:
                    await asyncio.gather(capture_task, return_exceptions=True)
                await self._stop_capture_safe(capture)

            async def close_session() -> None:
                if session is None:
                    return
                if opening is not None:
                    await asyncio.gather(opening, return_exceptions=True)
                if cancel_session:
                    with contextlib.suppress(Exception):
                        await session.cancel()
                with contextlib.suppress(Exception):
                    await session.__aexit__(None, None, None)

            await asyncio.gather(stop_capture(), close_session(), *pending, return_exceptions=True)
            self._reset_state()
            return True

    async def cancel(self, *, silent: bool = False) -> None:
        if await self._release(self._revision, cancel_session=True) and not silent:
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
        self._mode = "file"
        self._state = "transcribing"
        self._revision += 1
        revision = self._revision
        try:
            is_file = await asyncio.to_thread(path.is_file)
            if revision != self._revision:
                return
            if not is_file:
                self._reset_state()
                app.notify_toast(app.lang.t("voice_file_not_found", path=path_str))
                return
            target = await self._resolve_target(
                account_override=account_override, language_override=language_override
            )
        except asyncio.CancelledError:
            if revision == self._revision:
                self._reset_state()
            raise
        except Exception as exc:
            if revision == self._revision:
                self._reset_state()
                self._notify_exception(exc)
            return
        if revision != self._revision:
            return

        self._resolution = target
        self._started_at = time.monotonic()
        self._partial_text = path.name
        self._max_duration_seconds = None
        app._sync_chrome_only()

        async def _run() -> Any:
            limits = await self._get_limits(target.account_key)
            eff_lang = target.language if limits.supports_language_hint else None
            await app.backend.audio.validate(target.account_key, path)
            return await app.backend.audio.transcribe(
                target.account_key,
                path,
                language=eff_lang,
            )

        task = asyncio.create_task(_run())
        self._file_task = task
        try:
            result = await task
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if revision == self._revision:
                self._notify_exception(exc)
            return
        finally:
            if revision == self._revision:
                self._file_task = None
                self._reset_state()

        if revision == self._revision:
            self._insert_transcript(result.text, provider=result.provider or target.provider)

    async def shutdown(self) -> None:
        await self.cancel(silent=True)


__all__ = ["VoiceController", "VoiceSnapshot", "VoiceState"]
