"""Comprehensive unit, integration, race, v2-contract, and perf tests for core TUI modules."""

from __future__ import annotations

import asyncio
import json
import math
import tempfile
import time
import unittest
from array import array
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from siopechat_backend import (
    AudioStreamEvent,
    BroadcastEvent,
    EventNames,
    MessageRecord,
    ModelInfo,
    RateLimitedError,
    ResearchRecord,
    SearchResult,
    StreamUpdate,
    SyncAccountResult,
)

from tests.fakes import open_fake_backend
from tui.app import SiopeApp
from tui.audio.capture import (
    CHUNK_SAMPLES,
    TARGET_SAMPLE_RATE,
    AudioLevelMeter,
    SoundDeviceCapture,
    analyze_pcm16_frame,
    resample_pcm16_mono,
)
from tui.shortcuts import ShortcutManager, locked_action_for_key, normalize_key
from tui.state import EphemeralCard, PaneState, StreamManager
from tui.tui_config import TuiConfigStore
from tui.updater import check_package_update


def _sine_pcm16(
    freq_hz: float,
    *,
    amplitude: int = 9000,
    samples: int = CHUNK_SAMPLES,
    rate: int = TARGET_SAMPLE_RATE,
    channels: int = 1,
) -> bytes:
    arr = array("h")
    for idx in range(samples):
        val = int(amplitude * math.sin(2.0 * math.pi * freq_hz * idx / rate))
        for _ in range(channels):
            arr.append(val)
    return arr.tobytes()


class _FakeMicCapture:
    backend_name = "fake-mic"

    def __init__(self, *, chunks: list[bytes] | None = None) -> None:
        self.started = False
        self.stopped = False
        self._initial = chunks if chunks is not None else [_sine_pcm16(440.0, amplitude=7000)]
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def start(self) -> None:
        self.started = True
        for chunk in self._initial:
            await self._queue.put(chunk)

    def signal_stop(self) -> None:
        self._queue.put_nowait(None)

    async def stop(self) -> None:
        self.stopped = True
        self._queue.put_nowait(None)

    async def chunks(self) -> AsyncIterator[bytes]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item


class _RealV2AudioSession:
    """Faithfully mirrors real v2 `ManagedAudioSession`: `finish()` returns `None`."""

    def __init__(self, *, on_finish_events: list[AudioStreamEvent] | None = None) -> None:
        self.entered = False
        self.finished = False
        self.cancelled = False
        self.exited = False
        self.sent_chunks: list[bytes] = []
        self._on_finish_events = list(on_finish_events or [])
        self._queue: asyncio.Queue[AudioStreamEvent | None] = asyncio.Queue()

    async def __aenter__(self) -> _RealV2AudioSession:
        self.entered = True
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        del exc_type, exc, tb
        self.exited = True
        await self._queue.put(None)

    async def send(self, pcm: bytes) -> None:
        self.sent_chunks.append(pcm)

    async def finish(self) -> None:
        self.finished = True
        for ev in self._on_finish_events:
            await self._queue.put(ev)
        await self._queue.put(None)

    async def cancel(self) -> None:
        self.cancelled = True
        await self._queue.put(None)

    async def push_event(self, ev: AudioStreamEvent | None) -> None:
        await self._queue.put(ev)

    async def events(self) -> AsyncIterator[AudioStreamEvent]:
        while True:
            ev = await self._queue.get()
            if ev is None:
                break
            yield ev


class CoreControllersAndStreamTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------------
    # StreamController & StreamManager v2 contracts, races, cancellations
    # ------------------------------------------------------------------

    async def test_stream_tool_trace_research_and_verification_v2_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                chat = await backend.chats.create(acc.key, title="Tools")
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    pane.apply_summary(chat)
                    toasts: list[str] = []
                    orig_toast = app.notify_toast

                    def _capture_toast(msg: str, **kw: object) -> None:
                        toasts.append(msg)
                        orig_toast(msg, **kw)  # type: ignore[arg-type]

                    app.notify_toast = _capture_toast  # type: ignore[method-assign]
                    captured_thinking: list[str] = []

                    async def _stream() -> AsyncIterator[StreamUpdate]:
                        yield StreamUpdate(
                            kind="tool",
                            chat_id=chat.id,
                            part_id="t1",
                            text="https://example.com/docs",
                            metadata={"tool": "web_search"},
                        )
                        yield StreamUpdate(
                            kind="research_progress",
                            chat_id=chat.id,
                            progress_message="Scanning 12 sources",
                        )
                        yield StreamUpdate(
                            kind="verification_begin",
                            chat_id=chat.id,
                            progress_message="Verify browser session",
                        )
                        yield StreamUpdate(
                            kind="research_plan",
                            chat_id=chat.id,
                            research=ResearchRecord(
                                status="waiting_for_approval",
                                plan_title="Audit Plan",
                            ),
                        )
                        await asyncio.sleep(0)
                        captured_thinking.append(pane.live_thinking + pane.pending_live_thinking)
                        yield StreamUpdate(kind="text_end", chat_id=chat.id, text="Done")

                    app.start_turn_stream(pane, _stream)
                    while app.streams.is_pane_streaming(pane):
                        await asyncio.sleep(0.01)

                    thinking_dump = "\n".join(captured_thinking)
                    self.assertIn("⚙ web_search: https://example.com/docs", thinking_dump)
                    self.assertNotIn("{'tool':", thinking_dump)
                    self.assertIn("⚙ research: Scanning 12 sources", thinking_dump)
                    self.assertTrue(any("Verify browser session" in t for t in toasts))
                    self.assertTrue(any("/research start" in t for t in toasts))
                    self.assertFalse(any("/research-start" in t for t in toasts))

    async def test_stream_error_event_cleans_orphan_pending_user_and_skips_title_sync(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                app = SiopeApp(backend)
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    pane.account_key = acc.key
                    pane.chat_id = None
                    pane.messages = [
                        MessageRecord(
                            id="pending_u_123", chat_id="", ordinal=0, role="user", text="hi"
                        )
                    ]

                    async def _err_stream() -> AsyncIterator[StreamUpdate]:
                        yield StreamUpdate(
                            kind="rate_limited",
                            chat_id="",
                            error="Too many requests",
                            metadata={"retry_after": 12},
                        )

                    with (
                        patch.object(app.stream, "safe_sync_chat", new=AsyncMock()) as mock_sync,
                        patch.object(
                            app.stream, "delayed_title_sync", new=AsyncMock()
                        ) as mock_title,
                    ):
                        app.start_turn_stream(pane, _err_stream)
                        while app.streams.is_pane_streaming(pane):
                            await asyncio.sleep(0.01)
                        await pilot.pause()
                        self.assertFalse(pane.streaming)
                        self.assertEqual(pane.messages, [])
                        self.assertIn("12", str(app.status_bar._toast))
                        mock_sync.assert_not_awaited()
                        mock_title.assert_not_awaited()

    async def test_queued_draft_followup_reuses_bound_chat_after_pane_navigates_away(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                first_started = asyncio.Event()
                release_first = asyncio.Event()
                created_ids: list[str] = []
                sent_targets: list[tuple[str, str]] = []
                orig_create = backend.chats.create
                orig_send = backend.messages.send

                async def _tracked_create(*args: object, **kwargs: object):
                    res = await orig_create(*args, **kwargs)  # type: ignore[arg-type]
                    created_ids.append(res.id)
                    return res

                async def _tracked_send(chat_id: str, prompt: str, **kwargs: object):
                    sent_targets.append((chat_id, prompt))
                    if prompt == "first":
                        first_started.set()
                        await release_first.wait()
                    async for upd in orig_send(chat_id, prompt, **kwargs):  # type: ignore[arg-type]
                        yield upd

                backend.chats.create = _tracked_create  # type: ignore[method-assign]
                backend.messages.send = _tracked_send  # type: ignore[method-assign]

                app = SiopeApp(backend)
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    pane.account_key = acc.key
                    pane.chat_id = None

                    await app.stream.send_prompt(pane, "first")
                    await asyncio.wait_for(first_started.wait(), timeout=2.0)
                    # Queue second message on the same pane while first is still streaming.
                    await app.stream.send_prompt(pane, "second")
                    # Navigate pane away to a fresh draft before second starts.
                    pane.reset_conversation(account_key=acc.key)
                    release_first.set()

                    for _ in range(200):
                        if len(sent_targets) >= 2 and not app.streams.is_streaming(created_ids[0]):
                            break
                        await asyncio.sleep(0.01)

                    # Only ONE chat should have been created; both prompts went to that chat.
                    self.assertEqual(len(created_ids), 1)
                    self.assertEqual(
                        sent_targets, [(created_ids[0], "first"), (created_ids[0], "second")]
                    )

    async def test_detached_stream_evict_failure_and_cancel_all_shutdown_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                chat = await backend.chats.create(acc.key, title="Detached")
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    pane.apply_summary(chat)
                    gate = asyncio.Event()

                    async def _stream() -> AsyncIterator[StreamUpdate]:
                        yield StreamUpdate(kind="text_delta", chat_id=chat.id, delta="hello")
                        await gate.wait()
                        yield StreamUpdate(kind="text_end", chat_id=chat.id, text="hello")

                    with patch.object(
                        backend.chats, "evict", side_effect=RuntimeError("daemon busy")
                    ) as mock_evict:
                        app.start_turn_stream(pane, _stream)
                        await asyncio.sleep(0.01)
                        # Navigate pane away so stream completes detached and attempts evict.
                        pane.reset_conversation(account_key=acc.key)
                        gate.set()
                        while app.streams.is_streaming(chat.id):
                            await asyncio.sleep(0.01)
                        mock_evict.assert_awaited_once_with(chat.id)

        # StreamManager.cancel_all() suppresses on_done during shutdown.
        mgr = StreamManager()
        done_called = False
        started = asyncio.Event()

        async def _hang() -> AsyncIterator[StreamUpdate]:
            started.set()
            await asyncio.Future()
            yield StreamUpdate(kind="completed", chat_id="c1")

        async def _on_done(*_a: object, **_kw: object) -> None:
            nonlocal done_called
            done_called = True

        async def _noop(*_a: object, **_kw: object) -> None:
            return None

        mgr.start_stream("c1", _hang, on_update=_noop, on_done=_on_done, on_error=_noop)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await mgr.cancel_all()
        self.assertTrue(mgr.is_closed)
        self.assertFalse(done_called)

    # ------------------------------------------------------------------
    # SessionController: races, eviction, v2 events, sync cache refresh
    # ------------------------------------------------------------------

    async def test_rapid_load_chat_race_does_not_overwrite_newer_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                chat_a = await backend.chats.create(acc.key, title="Chat A")
                chat_b = await backend.chats.create(acc.key, title="Chat B")
                app = SiopeApp(backend)
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    app.completion_cache.invalidate("chats")
                    entered_a = asyncio.Event()
                    release_a = asyncio.Event()
                    orig_get = backend.chats.get_summary

                    async def _slow_a(cid: str):
                        if cid == chat_a.id:
                            entered_a.set()
                            await release_a.wait()
                        return await orig_get(cid)

                    backend.chats.get_summary = _slow_a  # type: ignore[method-assign]
                    pane = app.workspace.focused
                    task_a = asyncio.create_task(
                        app.session.load_chat_into_pane(pane.pane_id, chat_a.id)
                    )
                    await asyncio.wait_for(entered_a.wait(), timeout=2.0)
                    await app.session.load_chat_into_pane(pane.pane_id, chat_b.id)
                    release_a.set()
                    await task_a
                    if pane.loading_task is not None:
                        await pane.loading_task

                    self.assertEqual(pane.chat_id, chat_b.id)
                    self.assertEqual(pane.chat_title, "Chat B")

    async def test_close_pane_and_enforce_bounds_survive_evict_error_and_cancel_tasks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                chat1 = await backend.chats.create(acc.key, title="One")
                chat2 = await backend.chats.create(acc.key, title="Two")
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    app.workspace.focused.apply_summary(chat1)
                    await app.split_focused("h")
                    pane2 = app.workspace.focused
                    pane2.apply_summary(chat2)

                    deferred_cancelled = False

                    async def _fake_deferred() -> None:
                        nonlocal deferred_cancelled
                        try:
                            await asyncio.Future()
                        except asyncio.CancelledError:
                            deferred_cancelled = True
                            raise

                    deferred_task = asyncio.create_task(_fake_deferred())
                    app._deferred_precompute_tasks[pane2.pane_id] = deferred_task
                    await asyncio.sleep(0)
                    with patch.object(
                        backend.chats, "evict", side_effect=RuntimeError("evict boom")
                    ):
                        await app.close_focused_pane()
                    await asyncio.gather(deferred_task, return_exceptions=True)
                    self.assertEqual(len(app.workspace.panes), 1)
                    self.assertTrue(deferred_cancelled)
                    self.assertTrue(deferred_task.cancelled())
                    self.assertNotIn(pane2.pane_id, app._deferred_precompute_tasks)

    async def test_session_handles_v2_account_and_update_events_and_forces_sync_cache(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                app = SiopeApp(backend)
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    self.assertIn(acc.key, app._accounts_cache)

                    # ACCOUNT_AUTH_REQUIRED triggers localized toast + cache refresh
                    await backend.events.emit(
                        BroadcastEvent(
                            event_type=EventNames.ACCOUNT_AUTH_REQUIRED,
                            account_key=acc.key,
                        )
                    )
                    await pilot.pause()
                    self.assertEqual(str(app.status_bar._toast), app.lang.t("toast_auth_expired"))

                    # UPDATE_AVAILABLE updates welcome update banner state
                    await backend.events.emit(
                        BroadcastEvent(
                            event_type=EventNames.UPDATE_AVAILABLE,
                            data={"package_name": "siopechat", "latest_version": "9.9.9"},
                        )
                    )
                    await pilot.pause()
                    self.assertEqual(app.available_update_version, "9.9.9")

                    # ACCOUNT_REMOVED removes account from app._accounts_cache
                    await backend.accounts.remove(acc.key)
                    await pilot.pause()
                    self.assertNotIn(acc.key, app._accounts_cache)

                    # run_background_sync forces refresh on changed catalogs even when warm
                    acc2 = await backend.accounts.import_cookies(
                        "gemini", [{"name": "SAPISID", "value": "tok"}]
                    )
                    app.completion_cache.set_models(acc2.key, ())
                    app.completion_cache.set_chats(acc2.key, ())
                    with (
                        patch.object(
                            backend,
                            "sync_account",
                            new=AsyncMock(
                                return_value=SyncAccountResult(
                                    chats_changed=True, projects_synced=0, models_synced=1
                                )
                            ),
                        ),
                        patch.object(
                            app.session, "load_models_catalog", new=AsyncMock(return_value=False)
                        ) as m_models,
                        patch.object(app.session, "load_chats_catalog", new=AsyncMock()) as m_chats,
                    ):
                        await app.session.run_background_sync(account_key=acc2.key, notify=False)
                        m_models.assert_awaited_once_with(acc2.key)
                        m_chats.assert_awaited_once_with(acc2.key)

                    # Silent sync (notify=False, any_changed=False) still refreshes live capabilities
                    from dataclasses import replace as dc_replace

                    app._accounts_cache[acc2.key] = ("chat",)
                    backend.accounts._items[acc2.key] = dc_replace(
                        backend.accounts._items[acc2.key],
                        capabilities=("chat", "models", "projects", "delete", "rename"),
                    )
                    with patch.object(
                        backend,
                        "sync_account",
                        new=AsyncMock(
                            return_value=SyncAccountResult(
                                chats_changed=False, projects_synced=0, models_synced=0
                            )
                        ),
                    ):
                        await app.session.run_background_sync(account_key=acc2.key, notify=False)
                    self.assertEqual(
                        app._accounts_cache[acc2.key],
                        ("chat", "models", "projects", "delete", "rename"),
                    )

    # ------------------------------------------------------------------
    # Real v2 AudioController & capture edge cases
    # ------------------------------------------------------------------

    async def test_voice_real_v2_finish_none_events_error_and_rate_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                app = SiopeApp(backend)
                app.voice._capture_factory = _FakeMicCapture
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()

                    # 1. Real v2 finish() returns None; final transcript arrives via events()
                    sess_ok = _RealV2AudioSession(
                        on_finish_events=[
                            AudioStreamEvent(kind="final", text="hello from v2", is_final=True)
                        ]
                    )
                    with patch.object(
                        backend.audio, "session", new=AsyncMock(return_value=sess_ok)
                    ):
                        await app.voice.start()
                        await asyncio.sleep(0.02)
                        await app.voice.finish()
                        self.assertFalse(app.voice.is_active)
                        self.assertEqual(app.composer.text, "hello from v2")

                    # 2. Real v2 AudioStreamEvent(kind="error") during transcribing surfaces toast
                    sess_err = _RealV2AudioSession(
                        on_finish_events=[
                            AudioStreamEvent(
                                kind="error", error="whisper upstream 503", is_final=True
                            )
                        ]
                    )
                    with patch.object(
                        backend.audio, "session", new=AsyncMock(return_value=sess_err)
                    ):
                        await app.voice.start()
                        await asyncio.sleep(0.02)
                        await app.voice.finish()
                        self.assertFalse(app.voice.is_active)
                        self.assertIn("whisper upstream 503", str(app.status_bar._toast))

                    # 3. Real v2 empty final transcript displays voice_empty toast (not silent!)
                    sess_empty = _RealV2AudioSession(
                        on_finish_events=[AudioStreamEvent(kind="final", text="   ", is_final=True)]
                    )
                    with patch.object(
                        backend.audio, "session", new=AsyncMock(return_value=sess_empty)
                    ):
                        await app.voice.start()
                        await asyncio.sleep(0.02)
                        await app.voice.finish()
                        self.assertEqual(str(app.status_bar._toast), app.lang.t("voice_empty"))

                    # 4. Real v2 RateLimitedError surfaces localized rate-limit toast
                    with patch.object(
                        backend.audio,
                        "session",
                        new=AsyncMock(side_effect=RateLimitedError("slow down", retry_after=9.0)),
                    ):
                        await app.voice.start()
                        await asyncio.sleep(0.03)
                        await pilot.pause()
                        self.assertFalse(app.voice.is_active)
                        self.assertIn("9", str(app.status_bar._toast))

    async def test_voice_cancel_during_session_open_discards_orphan_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                entered = asyncio.Event()
                release = asyncio.Event()
                orphan_sess = _RealV2AudioSession()

                async def _slow_open(*_a: object, **_kw: object) -> _RealV2AudioSession:
                    entered.set()
                    await release.wait()
                    return orphan_sess

                app = SiopeApp(backend)
                app.voice._capture_factory = _FakeMicCapture
                with (
                    patch.object(app, "_sync_chrome_only"),
                    patch.object(backend.audio, "session", side_effect=_slow_open),
                ):
                    await app.voice.start()
                    await asyncio.wait_for(entered.wait(), timeout=2.0)
                    # Cancel before session finishes opening
                    cancel_task = asyncio.create_task(app.voice.cancel(silent=True))
                    await asyncio.sleep(0.01)
                    release.set()
                    await asyncio.wait_for(cancel_task, timeout=2.0)
                    self.assertFalse(app.voice.is_active)
                    self.assertIsNone(app.voice._session)
                    if orphan_sess.entered or orphan_sess.cancelled:
                        self.assertTrue(orphan_sess.cancelled)
                        self.assertTrue(orphan_sess.exited)

    async def test_audio_meter_width_and_sounddevice_rate_before_start(self) -> None:
        meter = AudioLevelMeter(width=2)
        self.assertEqual(len(meter.snapshot()), 4)
        meter.push(_sine_pcm16(600.0, amplitude=7000))
        self.assertEqual(len(meter.snapshot()), 4)

        # Verify SoundDeviceCapture sets _src_rate/_src_channels BEFORE stream.start()
        cap = SoundDeviceCapture()
        seen_specs: list[tuple[int, int]] = []

        class _ImmediateCallbackStream:
            def __init__(self, *, callback, **_kw: object) -> None:
                self._cb = callback

            def start(self) -> None:
                seen_specs.append((cap._src_rate, cap._src_channels))
                # Fire an immediate callback during start() at 48 kHz stereo
                raw = _sine_pcm16(440.0, samples=1440, rate=48000, channels=2)
                self._cb(raw, 1440, None, None)

            def stop(self) -> None:
                pass

            def close(self) -> None:
                pass

        class _FakeSD48k:
            @staticmethod
            def query_devices(kind: str = "input"):
                del kind
                return {"default_samplerate": 48000, "max_input_channels": 2}

            @staticmethod
            def RawInputStream(**kw: object):
                if kw.get("samplerate") == 16000 or kw.get("channels") == 1:
                    raise OSError("only 48kHz stereo supported")
                return _ImmediateCallbackStream(**kw)  # type: ignore[arg-type]

        with (
            patch.dict("sys.modules", {"sounddevice": _FakeSD48k}),
            patch("tui.audio.capture._cached_stream_spec", None),
        ):
            await cap.start()
            await asyncio.sleep(0.01)
            chunk = await asyncio.wait_for(cap._queue.get(), timeout=1.0)
            await cap.stop()

        self.assertEqual(seen_specs[0], (48000, 2))
        self.assertIsNotNone(chunk)
        # 1440 stereo frames @ 48 kHz downmixed & resampled to 16 kHz mono = 480 samples = 960 bytes
        self.assertEqual(len(chunk or b""), 480 * 2)

    # ------------------------------------------------------------------
    # App persistence, shutdown safety, picker/actions/updater fixes
    # ------------------------------------------------------------------

    async def test_theme_thinking_shortcuts_persist_in_tui_config_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                app = SiopeApp(backend)
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    await app.set_theme_name("cyber")
                    await app.action_toggle_thinking()
                    app.shortcuts.assign("pane_next", "ctrl+j")
                    await app.persist_shortcuts()

                cfg = TuiConfigStore(backend.paths.config_dir).load()
                self.assertEqual(cfg.theme, "cyber")
                self.assertTrue(cfg.show_thinking)
                self.assertEqual(cfg.shortcuts.get("pane_next"), "ctrl+j")

                # New SiopeApp instance restores all three cleanly from tui-config.json!
                app2 = SiopeApp(backend)
                self.assertEqual(app2.app_theme.name, "cyber")
                self.assertTrue(app2.show_thinking)
                self.assertEqual(app2.shortcuts.key_for("pane_next"), "ctrl+j")

    async def test_shutdown_from_bg_task_does_not_self_cancel_and_premount_state_safe(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                app = SiopeApp(backend)
                # Calling on_daemon_state_change before mount must never raise
                app.on_daemon_state_change("updating")
                self.assertEqual(app.daemon_state, "updating")
                app.on_daemon_state_change("active")
                self.assertEqual(app.daemon_state, "active")

                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    completed_shutdown = False

                    async def _quit_from_bg() -> None:
                        nonlocal completed_shutdown
                        await app._shutdown_runtime()
                        completed_shutdown = True

                    task = app._spawn_bg(_quit_from_bg())
                    await asyncio.wait_for(task, timeout=2.0)
                    self.assertTrue(completed_shutdown)

    async def test_picker_shortcuts_labels_search_select_and_grouped_effort_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                # Grouped chatmode models (instant vs thinking)
                grouped_models = [
                    ModelInfo(id="gpt-5-3-instant", title="GPT-5.3 Instant", provider="chatgpt"),
                    ModelInfo(id="gpt-5-3-thinking", title="GPT-5.3 Thinking", provider="chatgpt"),
                ]
                backend._models_by_account[acc.key] = list(grouped_models)
                backend._remote_models_by_account[acc.key] = list(grouped_models)
                chat = await backend.chats.create(acc.key, title="Searchable")
                msg_u = MessageRecord(id="m_u1", chat_id=chat.id, ordinal=0, role="user", text="q")
                msg_a = MessageRecord(
                    id="m_a1", chat_id=chat.id, ordinal=1, role="assistant", text="needle"
                )
                backend.chats._messages[chat.id] = [msg_u, msg_a]

                app = SiopeApp(backend)
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    # Shortcuts picker must NOT prefix non-command extra actions with '/'
                    app.open_shortcuts_picker()
                    assert app.picker.model is not None
                    labels_by_id = {opt.id: opt.label for opt in app.picker.model.items}
                    self.assertEqual(labels_by_id["effort_cycle"], "effort_cycle")
                    self.assertEqual(labels_by_id["effort_cycle_prev"], "effort_cycle_prev")
                    self.assertEqual(labels_by_id["pane_next"], "pane_next")
                    app.picker.show_model(None)

                    # Search hit awaits loading_task and highlights the matched turn
                    hit = SearchResult(
                        kind="message",
                        id="m_a1",
                        title="Searchable",
                        snippet="needle",
                        chat_id=chat.id,
                        message_id="m_a1",
                        ordinal=1,
                    )
                    await app.pickers._activate_search_hit(hit)
                    self.assertEqual(app.workspace.focused.chat_id, chat.id)
                    self.assertEqual(app.workspace.focused.selected_turn_index, 0)

                    # Grouped model effort cycle switches real model ID cleanly
                    pane = app.workspace.focused
                    pane.account_key = acc.key
                    pane.model = "gpt-5-3-instant"
                    pane.effort = None
                    app.completion_cache.invalidate("models")
                    await app.actions.step_effort(cycle=True, delta=1)
                    self.assertEqual(pane.model, "gpt-5-3-thinking")

    async def test_updater_concurrent_cache_writes_do_not_clobber_each_other(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "update_check.json"

            class _OfflineUpdater:
                async def check_update(self, pkg: str, **kw: object) -> object:
                    return SimpleNamespace(
                        package_name=pkg,
                        current_version=str(kw.get("current_version", "1.0.0")),
                        latest_version=None,
                        update_available=False,
                        install_method="pip",
                        upgrade_command=None,
                        release_url=None,
                        error=None,
                    )

            backend = SimpleNamespace(
                updater=_OfflineUpdater(), paths=SimpleNamespace(config_dir=Path(tmp))
            )

            def _fake_fetch(pkg: str) -> tuple[str, str]:
                return ("2.5.0" if pkg == "siopechat" else "2.1.0", f"https://pypi.org/p/{pkg}")

            with patch("tui.updater._fetch_pypi_latest_sync", side_effect=_fake_fetch):
                await asyncio.gather(
                    check_package_update(
                        backend, "siopechat", current_version="2.0.0", cache_path=cache
                    ),
                    check_package_update(
                        backend, "siopechat-backend", current_version="2.0.0", cache_path=cache
                    ),
                )

            saved = json.loads(cache.read_text(encoding="utf-8"))
            self.assertIn("siopechat", saved)
            self.assertIn("siopechat-backend", saved)
            self.assertEqual(saved["siopechat"]["latest_version"], "2.5.0")
            self.assertEqual(saved["siopechat-backend"]["latest_version"], "2.1.0")

    def test_shortcut_clear_unassigned_and_ephemeral_card_schedule_kind(self) -> None:
        mgr = ShortcutManager.from_settings_extra({})
        self.assertFalse(mgr.clear("pane_next"))
        ok, _ = mgr.assign("pane_next", "ctrl+j")
        self.assertTrue(ok)
        self.assertTrue(mgr.clear("pane_next"))
        self.assertFalse(mgr.clear("pane_next"))

        card = EphemeralCard(title="Schedules", body="## Daily", kind="schedule")
        self.assertEqual(card.kind, "schedule")

    # ------------------------------------------------------------------
    # Hot-path & event-loop performance budgets
    # ------------------------------------------------------------------

    async def test_hot_path_and_streaming_event_loop_perf_budgets(self) -> None:
        from tui.audio.capture import _audioop

        pcm16 = _sine_pcm16(440.0, samples=CHUNK_SAMPLES, rate=16000, channels=1)
        t0 = time.perf_counter()
        for _ in range(1000):
            analyze_pcm16_frame(pcm16)
        analyze_ms = (time.perf_counter() - t0) * 1000.0
        analyze_budget = 80.0 if _audioop is not None else 250.0
        self.assertLess(
            analyze_ms,
            analyze_budget,
            f"analyze_pcm16_frame x1000 too slow: {analyze_ms:.1f}ms",
        )

        pcm48_st = _sine_pcm16(440.0, samples=1440, rate=48000, channels=2)
        t0 = time.perf_counter()
        for _ in range(500):
            resample_pcm16_mono(pcm48_st, 48000, 16000, 2)
        resample_ms = (time.perf_counter() - t0) * 1000.0
        resample_budget = 120.0 if _audioop is not None else 250.0
        self.assertLess(
            resample_ms,
            resample_budget,
            f"resample_pcm16_mono x500 too slow: {resample_ms:.1f}ms",
        )

        sm = ShortcutManager.from_settings_extra({})
        keys = ("ctrl+b", "ctrl+x r", "alt+left", "a", "enter", "escape")
        t0 = time.perf_counter()
        for _ in range(4000):
            for k in keys:
                nk = normalize_key(k)
                locked_action_for_key(nk)
                sm.action_for_key(nk)
        keys_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(keys_ms, 120.0, f"shortcut lookup x24000 too slow: {keys_ms:.1f}ms")

        # Arrow navigation short-circuits without calling pane.turns() when no turn is selected.
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                app = SiopeApp(backend)
                pane = app.workspace.focused
                pane.selected_turn_index = None
                with patch.object(
                    PaneState, "turns", side_effect=AssertionError("should not scan")
                ):
                    self.assertFalse(app.actions.move_turn_selection_via_arrows(1))

                # High-frequency stream coalesces UI updates and keeps event loop responsive.
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                chat = await backend.chats.create(acc.key, title="Perf")
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    pane.apply_summary(chat)
                    sync_count = 0
                    orig_sync = app.sync_ui

                    def _count_sync(*a: object, **kw: object) -> None:
                        nonlocal sync_count
                        sync_count += 1
                        orig_sync(*a, **kw)  # type: ignore[arg-type]

                    app.sync_ui = _count_sync  # type: ignore[method-assign]

                    async def _fast_stream() -> AsyncIterator[StreamUpdate]:
                        for i in range(600):
                            yield StreamUpdate(kind="text_delta", chat_id=chat.id, delta="tok ")
                            if i % 40 == 0:
                                await asyncio.sleep(0)
                        yield StreamUpdate(kind="text_end", chat_id=chat.id, text="tok " * 600)

                    t_s0 = time.perf_counter()
                    app.start_turn_stream(pane, _fast_stream)
                    while app.streams.is_pane_streaming(pane):
                        await asyncio.sleep(0.005)
                    stream_ms = (time.perf_counter() - t_s0) * 1000.0
                    self.assertLess(sync_count, 30, f"Unbatched sync_ui storm: {sync_count}")
                    self.assertLess(stream_ms, 1500.0, f"Streaming too slow: {stream_ms:.1f}ms")


if __name__ == "__main__":
    unittest.main()
