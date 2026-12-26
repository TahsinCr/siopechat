"""Cross-platform PCM16 16 kHz microphone capture and real-time tone/level metering."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import math
import shutil
import sys
import warnings
from array import array
from collections import deque
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

try:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import audioop as _audioop  # type: ignore[import-not-found]
except ImportError:  # Python 3.13+
    _audioop = None

_IS_LITTLE_ENDIAN = sys.byteorder == "little"

TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1
TARGET_SAMPLE_WIDTH = 2
CHUNK_DURATION_MS = 30
CHUNK_SAMPLES = (TARGET_SAMPLE_RATE * CHUNK_DURATION_MS) // 1000
CHUNK_BYTES = CHUNK_SAMPLES * TARGET_CHANNELS * TARGET_SAMPLE_WIDTH


class MicCaptureError(RuntimeError):
    """Structured error raised when microphone capture cannot start or continue."""

    def __init__(self, message: str, *, code: str = "mic_error") -> None:
        RuntimeError.__init__(self, message)
        self.code = code


class AudioCaptureBackend(Protocol):
    """Abstract streaming PCM16 mono 16 kHz microphone capture source."""

    backend_name: str

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def chunks(self) -> AsyncIterator[bytes]: ...


def analyze_pcm16_frame(pcm: bytes) -> tuple[float, float]:
    """Compute perceptual `(level, tone)` in `[0.0, 1.0]` from little-endian PCM16 bytes."""
    even = len(pcm) - (len(pcm) % 2)
    if even < 2:
        return (0.0, 0.0)
    n = even // 2
    if _audioop is not None and _IS_LITTLE_ENDIAN:
        view = pcm if even == len(pcm) else memoryview(pcm)[:even]
        rms = float(_audioop.rms(view, 2))
        level = min(1.0, (rms / 8500.0) ** 0.55)
        if level <= 0.02:
            return (level, 0.0)
        crossings = int(_audioop.cross(view, 2))
        zcr = crossings / max(1, n - 1)
        tone = min(1.0, zcr / 0.35)
        return (level, tone)

    samples = array("h")
    samples.frombytes(memoryview(pcm)[:even])
    if not _IS_LITTLE_ENDIAN:
        samples.byteswap()
    if n <= 0:
        return (0.0, 0.0)

    it = iter(samples)
    prev = next(it)
    sum_sq = prev * prev
    crossings = 0
    for s in it:
        sum_sq += s * s
        if (prev < 0 <= s) or (prev >= 0 > s):
            crossings += 1
        prev = s

    rms = math.sqrt(sum_sq / n)
    level = min(1.0, (rms / 8500.0) ** 0.55)
    zcr = crossings / max(1, n - 1)
    tone = min(1.0, zcr / 0.35) if level > 0.02 else 0.0
    return (level, tone)


def resample_pcm16_mono(
    pcm: bytes,
    src_rate: int,
    dst_rate: int = TARGET_SAMPLE_RATE,
    src_channels: int = 1,
) -> bytes:
    """Downmix and linearly resample little-endian PCM16 audio to mono `dst_rate`."""
    if src_rate <= 0 or dst_rate <= 0:
        return pcm
    if src_rate == dst_rate and src_channels <= 1:
        return pcm
    ch = max(1, src_channels)
    frame_bytes = 2 * ch
    even = len(pcm) - (len(pcm) % frame_bytes)
    if even < frame_bytes:
        return b""

    if _audioop is not None and _IS_LITTLE_ENDIAN and ch <= 2:
        buf: bytes | memoryview = pcm if even == len(pcm) else memoryview(pcm)[:even]
        mono_bytes = _audioop.tomono(buf, 2, 0.5, 0.5) if ch == 2 else bytes(buf)
        if src_rate == dst_rate:
            return mono_bytes
        resampled, _ = _audioop.ratecv(mono_bytes, 2, 1, src_rate, dst_rate, None)
        return resampled

    raw = array("h")
    raw.frombytes(memoryview(pcm)[:even])
    if not _IS_LITTLE_ENDIAN:
        raw.byteswap()

    # Fast integer-factor decimation (e.g. 48 kHz -> 16 kHz, 32 kHz -> 16 kHz)
    # avoids per-sample slicing and float interpolation on Python 3.13+ (no audioop).
    if src_rate > dst_rate and src_rate % dst_rate == 0:
        step = src_rate // dst_rate
        if ch == 1:
            out = raw[::step]
        elif ch == 2:
            stride = step * 2
            out = array("h", ((a + b) >> 1 for a, b in zip(raw[0::stride], raw[1::stride])))
        else:
            stride = step * ch
            out = array("h", (sum(raw[i : i + ch]) // ch for i in range(0, len(raw), stride)))
        if not _IS_LITTLE_ENDIAN:
            out.byteswap()
        return out.tobytes()

    if ch == 2:
        mono = array("h", ((a + b) >> 1 for a, b in zip(raw[0::2], raw[1::2])))
    elif ch > 2:
        mono = array("h", (sum(raw[i : i + ch]) // ch for i in range(0, len(raw), ch)))
    else:
        mono = raw

    n = len(mono)
    if n == 0 or src_rate == dst_rate:
        if not _IS_LITTLE_ENDIAN:
            mono.byteswap()
        return mono.tobytes()

    out_len = max(1, int(round(n * dst_rate / src_rate)))
    ratio = (n - 1) / max(1, out_len - 1) if out_len > 1 else 0.0
    out = array("h")
    append = out.append
    for idx in range(out_len):
        pos = idx * ratio
        lo = int(pos)
        hi = lo + 1 if lo + 1 < n else n - 1
        frac = pos - lo
        val = int(round(mono[lo] * (1.0 - frac) + mono[hi] * frac))
        if val < -32768:
            val = -32768
        elif val > 32767:
            val = 32767
        append(val)

    if not _IS_LITTLE_ENDIAN:
        out.byteswap()
    return out.tobytes()


class AudioLevelMeter:
    """Rolling smoothed `(level, tone)` history for voice-reactive equalizer rendering."""

    def __init__(self, width: int = 14) -> None:
        self._width = max(4, width)
        self._bars: deque[tuple[float, float]] = deque(
            [(0.0, 0.0)] * self._width, maxlen=self._width
        )
        self.current_level: float = 0.0
        self.current_tone: float = 0.0
        self._ticks_since_push: int = 0

    def push(self, pcm: bytes) -> tuple[float, float]:
        raw_level, raw_tone = analyze_pcm16_frame(pcm)
        alpha_lvl = 0.68 if raw_level >= self.current_level else 0.34
        self.current_level = self.current_level * (1.0 - alpha_lvl) + raw_level * alpha_lvl
        self.current_tone = self.current_tone * 0.45 + raw_tone * 0.55
        self._bars.append((self.current_level, self.current_tone))
        self._ticks_since_push = 0
        return (self.current_level, self.current_tone)

    def decay(self) -> None:
        """Apply gentle release decay on ticks when no new microphone chunk arrived."""
        self._ticks_since_push += 1
        if self._ticks_since_push < 2:
            return
        self.current_level *= 0.72
        self.current_tone *= 0.80
        self._bars.append((self.current_level, self.current_tone))

    def snapshot(self) -> tuple[tuple[float, float], ...]:
        return tuple(self._bars)


def _classify_portaudio_error(exc: Exception) -> MicCaptureError:
    text = str(exc).strip() or type(exc).__name__
    low = text.lower()
    if any(tok in low for tok in ("permission", "denied", "access", "not authorized")):
        return MicCaptureError(text, code="permission_denied")
    if any(
        tok in low for tok in ("no default", "no input", "device unavailable", "invalid device")
    ):
        return MicCaptureError(text, code="no_device")
    return MicCaptureError(text, code="stream_error")


_portaudio_spec_present: bool | None = None
_portaudio_usable: bool | None = None
_cached_stream_spec: tuple[int, int] | None = None


class SoundDeviceCapture:
    """Low-latency PortAudio/sounddevice RawInputStream capture on a dedicated cleaned-up thread."""

    backend_name = "sounddevice"

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=128)
        self._stream: Any = None
        self._running = False
        self._src_rate = TARGET_SAMPLE_RATE
        self._src_channels = TARGET_CHANNELS

    def _enqueue_threadsafe(self, chunk: bytes) -> None:
        if not self._running:
            return
        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(chunk)

    def _on_audio(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        del frames, time_info, status
        if not self._running or self._loop is None or self._loop.is_closed():
            return
        pcm = bytes(indata)
        if not pcm:
            return
        if self._src_rate != TARGET_SAMPLE_RATE or self._src_channels != TARGET_CHANNELS:
            pcm = resample_pcm16_mono(pcm, self._src_rate, TARGET_SAMPLE_RATE, self._src_channels)
            if not pcm:
                return
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._enqueue_threadsafe, pcm)

    def _open_stream(self) -> tuple[Any, int, int]:
        global _portaudio_usable, _cached_stream_spec
        try:
            import sounddevice as sd
        except Exception as exc:
            _portaudio_usable = False
            raise MicCaptureError(f"sounddevice unavailable: {exc}", code="no_backend") from exc

        candidates: list[tuple[int, int]] = []
        if _cached_stream_spec is not None:
            candidates.append(_cached_stream_spec)
        if (TARGET_SAMPLE_RATE, TARGET_CHANNELS) not in candidates:
            candidates.append((TARGET_SAMPLE_RATE, TARGET_CHANNELS))
        if _cached_stream_spec is None:
            with contextlib.suppress(Exception):
                dev = sd.query_devices(kind="input")
                default_sr = int(round(float(dev.get("default_samplerate") or 0)))
                max_ch = int(dev.get("max_input_channels") or 1)
                if default_sr > 0 and (default_sr, 1) not in candidates:
                    candidates.append((default_sr, 1))
                if max_ch >= 2 and (default_sr or TARGET_SAMPLE_RATE, 2) not in candidates:
                    candidates.append((default_sr or TARGET_SAMPLE_RATE, 2))

        last_exc: Exception | None = None
        for rate, ch in candidates:
            blocksize = max(160, (rate * CHUNK_DURATION_MS) // 1000)
            for extra_kwargs in ({"latency": "low"}, {}):
                stream = None
                try:
                    self._src_rate = rate
                    self._src_channels = ch
                    stream = sd.RawInputStream(
                        samplerate=rate,
                        blocksize=blocksize,
                        channels=ch,
                        dtype="int16",
                        callback=self._on_audio,
                        **extra_kwargs,
                    )
                    stream.start()
                    _portaudio_usable = True
                    _cached_stream_spec = (rate, ch)
                    return stream, rate, ch
                except Exception as exc:
                    if stream is not None:
                        self._close_stream(stream)
                    last_exc = exc
        assert last_exc is not None
        raise _classify_portaudio_error(last_exc) from last_exc

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._running = True
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="siopechat-mic")
        self._executor = executor
        try:
            stream, rate, ch = await self._loop.run_in_executor(executor, self._open_stream)
        except Exception:
            self._running = False
            self._executor = None
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        self._stream = stream
        self._src_rate = rate
        self._src_channels = ch

    def signal_stop(self) -> None:
        """Non-blocking cutoff: stop enqueueing chunks and release `chunks()` immediately."""
        self._running = False
        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)

    def _close_stream(self, stream: Any) -> None:
        with contextlib.suppress(Exception):
            stream.stop()
        with contextlib.suppress(Exception):
            stream.close()

    async def stop(self) -> None:
        self.signal_stop()
        stream = self._stream
        self._stream = None
        executor = self._executor
        self._executor = None
        if stream is not None and executor is not None:
            loop = self._loop or asyncio.get_running_loop()
            with contextlib.suppress(Exception):
                await loop.run_in_executor(executor, self._close_stream, stream)
        if executor is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(executor.shutdown, wait=True, cancel_futures=True)

    async def chunks(self) -> AsyncIterator[bytes]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item


def _ffmpeg_cmd(input_format: str, input_device: str) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        input_format,
        "-i",
        input_device,
        "-f",
        "s16le",
        "-ar",
        str(TARGET_SAMPLE_RATE),
        "-ac",
        str(TARGET_CHANNELS),
        "-",
    ]


def _subprocess_candidates(
    *,
    platform: str | None = None,
    which_fn: Any = None,
) -> list[tuple[str, list[str]]]:
    plat = platform if platform is not None else sys.platform
    which = which_fn or shutil.which
    out: list[tuple[str, list[str]]] = []

    if plat.startswith("linux"):
        if which("pw-record"):
            out.append(
                (
                    "pw-record",
                    [
                        "pw-record",
                        "--format=s16",
                        f"--rate={TARGET_SAMPLE_RATE}",
                        f"--channels={TARGET_CHANNELS}",
                        "-",
                    ],
                )
            )
        if which("parecord"):
            out.append(
                (
                    "parecord",
                    [
                        "parecord",
                        "--raw",
                        "--format=s16le",
                        f"--rate={TARGET_SAMPLE_RATE}",
                        f"--channels={TARGET_CHANNELS}",
                    ],
                )
            )
        if which("arecord"):
            out.append(
                (
                    "arecord",
                    [
                        "arecord",
                        "-q",
                        "-t",
                        "raw",
                        "-f",
                        "S16_LE",
                        "-r",
                        str(TARGET_SAMPLE_RATE),
                        "-c",
                        str(TARGET_CHANNELS),
                    ],
                )
            )
        if which("ffmpeg"):
            out.append(("ffmpeg", _ffmpeg_cmd("pulse", "default")))
    elif plat == "darwin":
        if which("ffmpeg"):
            out.append(("ffmpeg", _ffmpeg_cmd("avfoundation", ":0")))
    elif plat == "win32":
        if which("ffmpeg"):
            out.append(("ffmpeg", _ffmpeg_cmd("dshow", "audio=default")))

    if which("rec"):
        out.append(
            (
                "rec",
                [
                    "rec",
                    "-q",
                    "-t",
                    "raw",
                    "-b",
                    "16",
                    "-e",
                    "signed-integer",
                    "-r",
                    str(TARGET_SAMPLE_RATE),
                    "-c",
                    str(TARGET_CHANNELS),
                    "-",
                ],
            )
        )
    return out


class SubprocessCapture:
    """Fallback PCM16 16 kHz capture via native OS CLI recorder (`pw-record`/`arecord`/`ffmpeg`)."""

    def __init__(self, name: str, cmd: list[str]) -> None:
        self.backend_name = name
        self._cmd = cmd
        self._proc: asyncio.subprocess.Process | None = None
        self._running = False

    async def start(self) -> None:
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise MicCaptureError(f"{self.backend_name}: {exc}", code="stream_error") from exc
        self._running = True
        if self._proc.returncode is not None:
            err_bytes = await self._proc.stderr.read() if self._proc.stderr else b""
            detail = (
                err_bytes.decode("utf-8", errors="replace").strip()
                or f"exit {self._proc.returncode}"
            )
            self._running = False
            raise MicCaptureError(f"{self.backend_name}: {detail}", code="stream_error")

    def signal_stop(self) -> None:
        self._running = False

    async def stop(self) -> None:
        self._running = False
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()

    async def chunks(self) -> AsyncIterator[bytes]:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while self._running:
            data = await proc.stdout.read(CHUNK_BYTES)
            if not data:
                if self._running and proc.returncode not in (None, 0):
                    err = await proc.stderr.read() if proc.stderr else b""
                    msg = err.decode("utf-8", errors="replace").strip() or "Microphone stream ended"
                    raise MicCaptureError(msg, code="stream_error")
                break
            yield data


_sounddevice_warmed = False


def _has_sounddevice_module() -> bool:
    global _portaudio_spec_present
    if _portaudio_spec_present is None:
        _portaudio_spec_present = importlib.util.find_spec("sounddevice") is not None
    return _portaudio_spec_present


def is_sounddevice_warm() -> bool:
    """Return True if sounddevice warmup has already completed (or is already imported)."""
    return _sounddevice_warmed or "sounddevice" in sys.modules


def warmup_sounddevice() -> None:
    """Pre-import `sounddevice` so the first `/voice` press has zero PortAudio init lag."""
    global _portaudio_usable, _sounddevice_warmed
    if is_sounddevice_warm():
        _sounddevice_warmed = True
        return
    if not _has_sounddevice_module():
        _sounddevice_warmed = True
        return
    try:
        import sounddevice  # noqa: F401
    except Exception:
        _portaudio_usable = False
    finally:
        _sounddevice_warmed = True


def create_capture() -> AudioCaptureBackend:
    """Create the highest-performance capture backend without blocking the asyncio loop."""
    if _portaudio_usable is not False and _has_sounddevice_module():
        return SoundDeviceCapture()
    candidates = _subprocess_candidates()
    if candidates:
        name, cmd = candidates[0]
        return SubprocessCapture(name, cmd)
    raise MicCaptureError(
        "No microphone capture backend available (install PortAudio/libportaudio2 or pw-record/arecord/ffmpeg).",
        code="no_backend",
    )


__all__ = [
    "CHUNK_BYTES",
    "CHUNK_DURATION_MS",
    "CHUNK_SAMPLES",
    "TARGET_CHANNELS",
    "TARGET_SAMPLE_RATE",
    "TARGET_SAMPLE_WIDTH",
    "AudioCaptureBackend",
    "AudioLevelMeter",
    "MicCaptureError",
    "SoundDeviceCapture",
    "SubprocessCapture",
    "analyze_pcm16_frame",
    "create_capture",
    "is_sounddevice_warm",
    "resample_pcm16_mono",
    "warmup_sounddevice",
]
