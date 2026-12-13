"""Offline unit and Textual integration tests for `src/tui/audio` and `/voice*` commands."""

from __future__ import annotations

import asyncio
import math
import sys
import tempfile
import unittest
import wave
from array import array
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import Mock, patch

from siopechat_backend import AccountInfo, SiopeBackend, WebAIProviderType
from webaiprovider import Capability

from tests.fakes import FakeProviderRegistry
from tui.app import SiopeApp
from tui.audio import (
    CHUNK_SAMPLES,
    TARGET_SAMPLE_RATE,
    AudioLevelMeter,
    analyze_pcm16_frame,
    resample_pcm16_mono,
    resolve_voice_target,
)
from tui.audio.routing import VoiceRoutingError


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
        sample = int(amplitude * math.sin(2.0 * math.pi * freq_hz * idx / rate))
        for _ in range(channels):
            arr.append(sample)
    return arr.tobytes()


class FakeCaptureBackend:
    """In-memory PCM16 capture stub streaming realistic vocal tone frames."""

    backend_name = "fake"

    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def start(self) -> None:
        self.started = True
        await self._queue.put(_sine_pcm16(240.0, amplitude=7500))
        await self._queue.put(_sine_pcm16(1800.0, amplitude=5500))

    async def stop(self) -> None:
        self.stopped = True
        await self._queue.put(None)

    async def chunks(self) -> AsyncIterator[bytes]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item


class VoiceUnitAndIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_during_limits_lookup_never_opens_microphone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                app = SiopeApp(backend)
                entered, resume = asyncio.Event(), asyncio.Event()
                get_limits = backend.audio.get_limits
                capture_factory = Mock(side_effect=FakeCaptureBackend)
                app.voice._capture_factory = capture_factory

                async def delayed_limits(account_key: str):
                    entered.set()
                    await resume.wait()
                    return await get_limits(account_key)

                with (
                    patch.object(app, "_sync_chrome_only"),
                    patch.object(backend.audio, "get_limits", side_effect=delayed_limits),
                ):
                    start = asyncio.create_task(app.voice.start())
                    await asyncio.wait_for(entered.wait(), 2)
                    await app.voice.cancel(silent=True)
                    resume.set()
                    await asyncio.wait_for(start, 2)
                    await app.voice.shutdown()
                    capture_factory.assert_not_called()

    async def test_cancel_during_finalization_discards_late_transcript(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                app = SiopeApp(backend)
                app.voice._capture_factory = FakeCaptureBackend
                entered, resume = asyncio.Event(), asyncio.Event()

                async def late_result():
                    entered.set()
                    try:
                        await resume.wait()
                    except asyncio.CancelledError:
                        pass
                    return type("Result", (), {"text": "stale transcript", "provider": "chatgpt"})()

                with patch.object(app, "_sync_chrome_only"):
                    await app.voice.start()
                    session = app.voice._session
                    assert session is not None
                    with (
                        patch.object(session, "finish", side_effect=late_result),
                        patch.object(app.voice, "_insert_transcript") as insert,
                    ):
                        finish = asyncio.create_task(app.voice.finish())
                        await asyncio.wait_for(entered.wait(), 2)
                        await asyncio.wait_for(app.voice.cancel(silent=True), 2)
                        resume.set()
                        await asyncio.wait_for(finish, 2)
                        insert.assert_not_called()
                    self.assertFalse(app.voice.is_active)

    def test_pcm16_metering_tone_and_resampling(self) -> None:
        silent_lvl, silent_tone = analyze_pcm16_frame(b"\x00\x00" * 400)
        self.assertEqual(silent_lvl, 0.0)
        self.assertEqual(silent_tone, 0.0)

        low_lvl, low_tone = analyze_pcm16_frame(_sine_pcm16(220.0, amplitude=9000))
        high_lvl, high_tone = analyze_pcm16_frame(_sine_pcm16(2200.0, amplitude=9000))
        self.assertGreater(low_lvl, 0.5)
        self.assertGreater(high_lvl, 0.5)
        self.assertGreater(high_tone, low_tone)

        meter = AudioLevelMeter(width=8)
        meter.push(_sine_pcm16(800.0, amplitude=6000))
        snap = meter.snapshot()
        self.assertEqual(len(snap), 8)
        self.assertGreater(snap[-1][0], 0.3)

        # 48 kHz stereo -> 16 kHz mono resampler preserves expected duration length
        stereo_48k = _sine_pcm16(440.0, amplitude=4000, samples=4800, rate=48000, channels=2)
        mono_16k = resample_pcm16_mono(stereo_48k, 48000, 16000, src_channels=2)
        self.assertEqual(len(mono_16k), 1600 * 2)

    def test_voice_routing_auto_vs_fixed_account_and_chat_context(self) -> None:
        caps = (Capability.CHAT.value, Capability.TRANSCRIBE.value)
        accs = (
            AccountInfo(
                key="chatgpt:personal",
                provider="chatgpt",
                label="personal",
                enabled=True,
                capabilities=caps,
            ),
            AccountInfo(
                key="gemini:work", provider="gemini", label="work", enabled=True, capabilities=caps
            ),
            AccountInfo(
                key="gemini:alt", provider="gemini", label="alt", enabled=True, capabilities=caps
            ),
        )

        # Auto follows focused chat account and forwards chat_id
        r_auto = resolve_voice_target(
            accs,
            focused_account_key="chatgpt:personal",
            focused_chat_id="chat_123",
            default_account_key="gemini:work",
            configured_account_key=None,
            configured_language=None,
        )
        self.assertEqual(r_auto.account_key, "chatgpt:personal")
        self.assertEqual(r_auto.chat_id, "chat_123")
        self.assertTrue(r_auto.is_auto_account)
        self.assertIsNone(r_auto.language)

        # Fixed account keeps pinned STT account and suppresses mismatched chat_id
        r_fixed = resolve_voice_target(
            accs,
            focused_account_key="chatgpt:personal",
            focused_chat_id="chat_123",
            default_account_key="chatgpt:personal",
            configured_account_key="gemini:work",
            configured_language="tr",
        )
        self.assertEqual(r_fixed.account_key, "gemini:work")
        self.assertIsNone(r_fixed.chat_id)
        self.assertFalse(r_fixed.is_auto_account)
        self.assertEqual(r_fixed.language, "tr")

        # Ambiguous provider name raises VoiceRoutingError when focused account doesn't disambiguate
        with self.assertRaises(VoiceRoutingError) as amb:
            resolve_voice_target(
                accs,
                focused_account_key="chatgpt:personal",
                focused_chat_id=None,
                default_account_key=None,
                configured_account_key="gemini",
                configured_language=None,
            )
        self.assertEqual(amb.exception.msg_key, "voice_account_ambiguous")

    async def test_ctrl_h_dictation_enter_inserts_at_cursor_and_esc_cancels(self) -> None:
        registry = FakeProviderRegistry()
        captures: list[FakeCaptureBackend] = []

        def _cap_factory() -> FakeCaptureBackend:
            c = FakeCaptureBackend()
            captures.append(c)
            return c

        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "tok1"}, label="personal"
                )
                registry.created[acc.key].audio.result_text = "voice insert"

                app = SiopeApp(backend)
                app.voice._capture_factory = _cap_factory
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()

                    # Pre-populate composer with surrounding text and place cursor cleanly in the middle
                    app.composer.load_text("Hello [] world")
                    app.composer.set_cursor_from_offset(len("Hello ["))
                    app.composer.focus()
                    await pilot.pause()

                    # Ctrl+H starts recording without deleting characters
                    await pilot.press("ctrl+h")
                    await pilot.pause()
                    self.assertTrue(app.voice.is_recording)
                    self.assertTrue(captures[-1].started)
                    self.assertEqual(app.composer.text, "Hello [] world")

                    # Waveform indicator renders visibly in StreamingBarWidget
                    app._on_animation_tick()
                    await pilot.pause()
                    bar_plain = app.streaming_bar.render().plain
                    self.assertIn("chatgpt", bar_plain)
                    self.assertTrue(any(g in bar_plain for g in "▁▂▃▄▅▆▇█"))

                    # Enter finishes recording and inserts strictly at cursor position
                    await pilot.press("enter")
                    await pilot.pause()
                    await asyncio.sleep(0.05)
                    await pilot.pause()
                    self.assertFalse(app.voice.is_active)
                    self.assertTrue(captures[-1].stopped)
                    self.assertEqual(app.composer.text, "Hello [voice insert] world")

                    # Start again via Ctrl+H and cancel with Escape -> composer unchanged
                    await pilot.press("ctrl+h")
                    await pilot.pause()
                    self.assertTrue(app.voice.is_recording)
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertFalse(app.voice.is_active)
                    self.assertEqual(app.composer.text, "Hello [voice insert] world")

    async def test_voice_commands_settings_completers_and_voice_file(self) -> None:
        registry = FakeProviderRegistry()
        captures: list[FakeCaptureBackend] = []

        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "clip.wav"
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(_sine_pcm16(330.0, samples=3200))

            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc_cg = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "tok1"}, label="personal"
                )
                acc_gm = await backend.accounts.add_from_cookies(
                    WebAIProviderType.GEMINI, {"session": "tok2"}, label="work"
                )
                registry.created[acc_cg.key].audio.result_text = "chatgpt file text"
                registry.created[acc_gm.key].audio.result_text = "gemini pinned text"

                app = SiopeApp(backend)
                app.voice._capture_factory = lambda: (
                    captures.append(FakeCaptureBackend()) or captures[-1]
                )
                async with app.run_test(size=(120, 34)) as pilot:
                    await pilot.pause()

                    # No-arg queries show current auto defaults via toast
                    app.composer.load_text("/voice-provider")
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertIn("auto", app.status_bar._toast.lower())

                    app.composer.load_text("/voice-lang")
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertIn("auto", app.status_bar._toast.lower())

                    # Pin exact account and language
                    app.composer.load_text(f"/voice-provider {acc_gm.key}")
                    await pilot.press("enter")
                    await pilot.pause()
                    app.composer.load_text("/voice-lang tr")
                    await pilot.press("enter")
                    await pilot.pause()

                    extra = backend.settings.get().extra
                    self.assertEqual(extra["voice_account_key"], acc_gm.key)
                    self.assertEqual(extra["voice_language"], "tr")

                    # /voice with -lang: override uses pinned account + explicit lang
                    app.composer.load_text("/voice -lang:de")
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertTrue(app.voice.is_recording)
                    snap = app.voice.snapshot()
                    self.assertEqual(snap.account_key, acc_gm.key)
                    self.assertEqual(snap.language, "de")
                    await pilot.press("enter")
                    await pilot.pause()
                    await asyncio.sleep(0.05)
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "gemini pinned text")

                    # /voice-file transcribes WAV file cleanly at cursor
                    app.composer.load_text("Note: ")
                    app.composer.set_cursor_from_offset(len("Note: "))
                    from tui.commands.handlers import execute_command

                    existing_tasks = set(app._bg_tasks)
                    await execute_command(app, f"/voice-file `{wav_path}` {acc_cg.key} -lang:en")
                    await asyncio.wait_for(asyncio.gather(*(app._bg_tasks - existing_tasks)), 4)
                    self.assertEqual(app.composer.text, "Note: chatgpt file text")

                    started = asyncio.Event()
                    stopped = asyncio.Event()

                    async def blocked_transcription(*args, **kwargs):
                        started.set()
                        try:
                            await asyncio.Future()
                        finally:
                            stopped.set()

                    with patch.object(
                        backend.audio, "transcribe", side_effect=blocked_transcription
                    ):
                        app.composer.load_text(f"/voice-file `{wav_path}` {acc_cg.key} -lang:en")
                        await pilot.press("enter")
                        await asyncio.wait_for(started.wait(), 2)
                        await pilot.press("escape")
                        await asyncio.wait_for(stopped.wait(), 2)
                        await pilot.pause()
                    self.assertFalse(app.voice.is_active)
                    last_op, last_kwargs = registry.created[acc_cg.key].audio.calls[-1]
                    self.assertEqual(last_op, "transcribe")
                    self.assertEqual(last_kwargs["language"], "en")

                    # Autocomplete pickers work cleanly
                    app.composer.load_text("/voice-provider ")
                    app.composer.set_cursor_from_offset(len(app.composer.text))
                    await pilot.pause()
                    await asyncio.sleep(0.05)
                    self.assertIsNotNone(app.picker.model)
                    ids = [o.id for o in app.picker.model.items]
                    self.assertIn("auto", ids)
                    self.assertIn(acc_gm.key, ids)

    async def test_sounddevice_worker_thread_cleanup_and_parallel_lifecycle(self) -> None:
        from unittest.mock import patch

        from tui.audio.capture import SoundDeviceCapture

        cap = SoundDeviceCapture()
        fake_stream_calls: list[str] = []

        class _FakeRawStream:
            def __init__(self, **_kwargs):
                fake_stream_calls.append("init")

            def start(self) -> None:
                fake_stream_calls.append("start")

            def stop(self) -> None:
                fake_stream_calls.append("stop")

            def close(self) -> None:
                fake_stream_calls.append("close")

        class _FakeSD:
            @staticmethod
            def query_devices(kind: str = "input"):
                del kind
                return {"default_samplerate": 16000, "max_input_channels": 1}

            RawInputStream = _FakeRawStream

        with (
            patch.dict("sys.modules", {"sounddevice": _FakeSD}),
            patch("tui.audio.capture._cached_stream_spec", None),
        ):
            await cap.start()
            self.assertIsNotNone(cap._executor)
            await cap.stop()
            self.assertIsNone(cap._executor)
            self.assertIsNone(cap._stream)
            self.assertEqual(fake_stream_calls, ["init", "start", "stop", "close"])

        # Instant recording start: capture opens and records pre-roll BEFORE session handshake completes
        sess_gate = asyncio.Event()
        sent_chunks: list[bytes] = []

        class _PreRollCapture:
            backend_name = "preroll"

            def __init__(self) -> None:
                self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()

            async def start(self) -> None:
                await self._queue.put(_sine_pcm16(440.0, amplitude=7000))

            def signal_stop(self) -> None:
                self._queue.put_nowait(None)

            async def stop(self) -> None:
                self._queue.put_nowait(None)

            async def chunks(self) -> AsyncIterator[bytes]:
                while True:
                    item = await self._queue.get()
                    if item is None:
                        break
                    yield item

        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "tok1"}, label="personal"
                )
                orig_session = registry.created[acc.key].audio.session

                def _delayed_session(**kwargs):
                    sess = orig_session(**kwargs)
                    orig_enter = sess.__aenter__
                    orig_send = sess.send

                    async def _enter():
                        await sess_gate.wait()
                        return await orig_enter()

                    async def _send(chunk: bytes) -> None:
                        sent_chunks.append(chunk)
                        await orig_send(chunk)

                    sess.__aenter__ = _enter
                    sess.send = _send
                    return sess

                registry.created[acc.key].audio.session = _delayed_session
                app = SiopeApp(backend)
                app.voice._capture_factory = _PreRollCapture
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    # start() returns immediately even though session.__aenter__ is still blocked!
                    await asyncio.wait_for(app.voice.start(), timeout=0.5)
                    self.assertTrue(app.voice.is_recording)
                    await pilot.pause()
                    # Release session handshake and finish; pre-roll chunk MUST have been flushed!
                    sess_gate.set()
                    await app.voice.finish()
                    self.assertFalse(app.voice.is_active)
                    self.assertGreaterEqual(len(sent_chunks), 1)

    async def test_live_partial_events_render_immediately_and_surface_downlink_errors(self) -> None:
        from webaiprovider import TranscriptionError, TranscriptionEvent

        registry = FakeProviderRegistry()
        partial_queue: asyncio.Queue[TranscriptionEvent | Exception | None] = asyncio.Queue()

        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.GEMINI, {"SAPISID": "tok"}, label="work"
                )
                orig_session = registry.created[acc.key].audio.session

                def _streaming_session(**kwargs):
                    sess = orig_session(**kwargs)

                    async def _events():
                        while True:
                            item = await partial_queue.get()
                            if item is None:
                                break
                            if isinstance(item, Exception):
                                raise item
                            yield item

                    sess.events = _events
                    return sess

                registry.created[acc.key].audio.session = _streaming_session
                app = SiopeApp(backend)
                app.voice._capture_factory = FakeCaptureBackend
                async with app.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
                    await app.voice.start()
                    self.assertTrue(app.voice.is_recording)

                    # Partial events must render in StreamingBarWidget immediately BEFORE finish()
                    await partial_queue.put(
                        TranscriptionEvent(type="partial", text="merhaba", delta="merhaba")
                    )
                    await asyncio.sleep(0.02)
                    await pilot.pause()
                    self.assertIn("merhaba", app.streaming_bar.render().plain)

                    await partial_queue.put(
                        TranscriptionEvent(type="partial", text="merhaba dünya", delta="dünya")
                    )
                    await asyncio.sleep(0.02)
                    await pilot.pause()
                    self.assertIn("merhaba dünya", app.streaming_bar.render().plain)

                    # Downlink error during recording must cancel cleanly and toast the error
                    await partial_queue.put(
                        TranscriptionError("downlink failed", provider="gemini")
                    )
                    await asyncio.sleep(0.05)
                    await pilot.pause()
                    self.assertFalse(app.voice.is_active)
                    self.assertIn("downlink failed", str(app.status_bar._toast))

    @unittest.skipIf(sys.platform == "win32", "requires POSIX pty")
    def test_pty_initial_frame_survives_fd2_devnull_redirect(self) -> None:
        import fcntl
        import os
        import pty
        import select
        import struct
        import subprocess
        import sys
        import termios
        import time

        if sys.platform == "win32":
            self.skipTest("POSIX PTY test only")

        script = "\n".join(
            [
                "import asyncio, os, sys, tempfile, time",
                "from unittest.mock import patch",
                "sys.path.insert(0, '.')",
                "sys.path.insert(0, 'src')",
                "from siopechat_backend import SiopeBackend",
                "from tests.fakes import FakeProviderRegistry",
                "from tui.app import SiopeApp",
                "def _dup2_storm():",
                "    devnull = os.open(os.devnull, os.O_WRONLY)",
                "    old = os.dup(2)",
                "    os.dup2(devnull, 2)",
                "    os.close(devnull)",
                "    time.sleep(0.35)",
                "    os.dup2(old, 2)",
                "    os.close(old)",
                "async def run():",
                "    with tempfile.TemporaryDirectory() as tmp:",
                "        async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:",
                "            with patch('tui.app.is_sounddevice_warm', return_value=False), patch('tui.app.warmup_sounddevice', side_effect=_dup2_storm):",
                "                app = SiopeApp(backend)",
                "                async def stop_soon():",
                "                    await asyncio.sleep(0.75)",
                "                    app.exit()",
                "                asyncio.create_task(stop_soon())",
                "                await app.run_async()",
                "asyncio.run(run())",
            ]
        )

        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 120, 0, 0))
        env = dict(os.environ)
        env["TERM"] = "xterm-256color"
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            start_new_session=True,
        )
        os.close(slave)

        chunks: list[bytes] = []
        os.set_blocking(master, False)
        deadline = time.monotonic() + 10.0
        try:
            while time.monotonic() < deadline:
                r, _, _ = select.select([master], [], [], 0.1)
                if master in r:
                    try:
                        data = os.read(master, 65536)
                        if not data:
                            break
                        chunks.append(data)
                    except OSError:
                        break
                if proc.poll() is not None:
                    while True:
                        try:
                            data = os.read(master, 65536)
                            if not data:
                                break
                            chunks.append(data)
                        except OSError:
                            break
                    break
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            os.close(master)

        txt = b"".join(chunks).decode("utf-8", errors="replace")
        self.assertGreaterEqual(
            txt.count("─"), 240, f"Missing input rules in PTY output: {len(txt)}B"
        )
        self.assertGreaterEqual(
            txt.count("›"), 1, f"Missing composer sigil in PTY output: {len(txt)}B"
        )
