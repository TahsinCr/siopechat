#!/usr/bin/env python3
"""Generate crisp headless Textual screenshots for SiopeChat documentation."""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from siopechat_backend import MessageRecord, PartRecord, SiopeBackend  # noqa: E402
from webaiprovider import ModelRef, WebAIProviderType  # noqa: E402

from tests.fakes import FakeProviderRegistry  # noqa: E402
from tui.app import SiopeApp  # noqa: E402
from tui.commands.handlers import execute_command  # noqa: E402
from tui.theme import DEFAULT_THEME  # noqa: E402

SCREENSHOT_SIZE = (114, 34)
OUT_DIR = ROOT / "assets"


def _export_png(app: SiopeApp, out_png: Path, *, title: str) -> None:
    svg_text = app.export_screenshot(title=title)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        with tempfile.NamedTemporaryFile("w", suffix=".svg", encoding="utf-8", delete=False) as tf:
            tf.write(svg_text)
            svg_path = Path(tf.name)
        try:
            subprocess.run(
                [rsvg, "-z", "2", "-o", str(out_png), str(svg_path)],
                check=True,
            )
        finally:
            svg_path.unlink(missing_ok=True)
        return
    out_svg = out_png.with_suffix(".svg")
    out_svg.write_text(svg_text, encoding="utf-8")
    print(f"Warning: rsvg-convert not found; wrote SVG to {out_svg}")


async def _seed_backend(backend: SiopeBackend, registry: FakeProviderRegistry) -> dict[str, Any]:
    acc_gpt = await backend.accounts.add_from_cookies(
        WebAIProviderType.CHATGPT, {"session": "tok-gpt"}, label="chatgpt"
    )
    acc_claude = await backend.accounts.add_from_cookies(
        WebAIProviderType.CLAUDE, {"sessionKey": "sk-claude"}, label="claude"
    )
    acc_gem = await backend.accounts.add_from_cookies(
        WebAIProviderType.GEMINI, {"__Secure-1PSID": "gem-tok"}, label="gemini"
    )
    acc_grok = await backend.accounts.add_from_cookies(
        WebAIProviderType.GROK, {"sso": "grok-tok"}, label="grok"
    )

    registry.created[acc_gpt.key].models._models = [
        ModelRef(provider="chatgpt", id="gpt-6-2-thinking", name="GPT-6.2 Thinking"),
        ModelRef(provider="chatgpt", id="gpt-6-2", name="GPT-6.2"),
        ModelRef(provider="chatgpt", id="gpt-6-thinking", name="GPT-6 Thinking"),
        ModelRef(provider="chatgpt", id="gpt-5-6-thinking", name="GPT-5.6 Sol"),
        ModelRef(provider="chatgpt", id="gpt-5-6-t-mini", name="GPT-5.6 Luna"),
    ]
    registry.created[acc_claude.key].models._models = [
        ModelRef(provider="claude", id="claude-sonnet-5-5", name="Sonnet 5.5"),
        ModelRef(provider="claude", id="claude-haiku-5-5", name="Haiku 5.5"),
        ModelRef(provider="claude", id="claude-sonnet-5", name="Sonnet 5"),
        ModelRef(provider="claude", id="claude-sonnet-4-6", name="Sonnet 4.6"),
    ]
    registry.created[acc_gem.key].models._models = [
        ModelRef(provider="gemini", id="gemini-neon", name="Gemini Neon"),
        ModelRef(provider="gemini", id="gemini-hydrogen", name="Gemini Hydrogen"),
        ModelRef(provider="gemini", id="gemini-auto", name="Gemini Auto"),
    ]
    registry.created[acc_grok.key].models._models = [
        ModelRef(provider="grok", id="fast", name="Grok 3"),
    ]

    proj = await backend.projects.create(acc_gpt.key, "Architecture")

    c_gpt = await backend.chats.create(
        acc_gpt.key, title="Distributed Cache Invalidation", project_id=proj.id
    )
    async for _ in backend.messages.send(
        c_gpt.id,
        "How should we invalidate edge caches without thundering herds?",
        model="gpt-6-2-thinking",
        effort="standard",
    ):
        pass

    c_claude = await backend.chats.create(acc_claude.key, title="Asyncio Backpressure")
    async for _ in backend.messages.send(
        c_claude.id,
        "Compare bounded asyncio.Queue vs Semaphore for stream consumers.",
        model="claude-sonnet-5-5",
        effort="medium",
    ):
        pass

    c_gem = await backend.chats.create(acc_gem.key, title="SQLite WAL Tuning")
    async for _ in backend.messages.send(
        c_gem.id,
        "Best PRAGMA settings for concurrent local TUI reads and writes?",
        model="gemini-neon",
        effort="standard",
    ):
        pass

    await backend.settings.update(
        language="en",
        extra={"theme": DEFAULT_THEME, "language_initialized": True, "show_thinking": True},
    )
    return {
        "gpt_acc": acc_gpt,
        "claude_acc": acc_claude,
        "gem_acc": acc_gem,
        "c_gpt": c_gpt,
        "c_claude": c_claude,
        "c_gem": c_gem,
    }


def _replace_assistant_reply(
    pane: Any,
    *,
    prompt_text: str,
    reply_text: str,
    thinking_text: str = "",
    model: str = "gpt-5",
    effort: str = "high",
) -> None:
    cid = pane.chat_id or "c"
    parts = [PartRecord(id="p_txt", kind="text", text=reply_text)]
    if thinking_text:
        parts.insert(0, PartRecord(id="p_th", kind="thinking", text=thinking_text))
    pane.messages = [
        MessageRecord(
            id=f"{cid}_u0",
            chat_id=cid,
            ordinal=0,
            role="user",
            text=prompt_text,
            parts=(PartRecord(id="u_txt", kind="text", text=prompt_text),),
            model=model,
            effort=effort,
        ),
        MessageRecord(
            id=f"{cid}_a0",
            chat_id=cid,
            ordinal=1,
            role="assistant",
            text=reply_text,
            parts=tuple(parts),
            model=model,
            effort=effort,
        ),
    ]


async def _load_rich_chat(
    app: SiopeApp,
    pane: Any,
    summary: Any,
    *,
    project_name: str | None = None,
    prompt_text: str,
    reply_text: str,
    thinking_text: str = "",
    model: str = "gpt-5",
    effort: str = "high",
) -> None:
    pane.apply_summary(summary, project_name=project_name)
    pane.loading_source = None
    _replace_assistant_reply(
        pane,
        prompt_text=prompt_text,
        reply_text=reply_text,
        thinking_text=thinking_text,
        model=model,
        effort=effort,
    )
    await app._precompute_pane_turns_offthread(pane, pane.messages)


async def generate_all() -> None:
    os.environ["SIOPECHAT_NO_UPDATE_CHECK"] = "1"
    registry = FakeProviderRegistry(stream_delay=0.002)
    with tempfile.TemporaryDirectory() as tmp:
        async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
            seeded = await _seed_backend(backend, registry)
            app = SiopeApp(backend)
            async with app.run_test(size=SCREENSHOT_SIZE) as pilot:
                await pilot.pause(0.1)

                # 1. Welcome screen with `!new v2.4.0` badge over previous `v2.3.0`
                import tui.widgets.chat_renderer as chat_renderer

                orig_version = chat_renderer.__version__
                chat_renderer.__version__ = "2.3.0"
                try:
                    app.available_update_version = "2.4.0"
                    app.workspace.focused.account_key = seeded["gpt_acc"].key
                    app.workspace.focused.provider = "chatgpt"
                    app.workspace.focused.model = "gpt-6-2-thinking"
                    app.workspace.focused.effort = "standard"
                    app.sync_ui()
                    await pilot.pause(0.1)
                    _export_png(app, OUT_DIR / "welcome.png", title="SiopeChat — Welcome")
                finally:
                    chat_renderer.__version__ = orig_version

                # 2. 3-pane split layout: left half (#0) + right top (#1) + right bottom (#2)
                app.available_update_version = None
                p0_id = app.workspace.focused_id
                await app.split_focused("h")
                p1_id = app.workspace.focused_id
                await app.split_focused("v")
                p2_id = app.workspace.focused_id

                await _load_rich_chat(
                    app,
                    app.workspace.panes[p0_id],
                    seeded["c_gpt"],
                    project_name="Architecture",
                    prompt_text="How should we invalidate edge caches without thundering herds?",
                    thinking_text="Evaluating stale-while-revalidate vs probabilistic early expiration.",
                    reply_text=(
                        "Use **lease-based singleflight** + **stale-while-revalidate**:\n\n"
                        "1. Serve stale entries while one worker refreshes in the background.\n"
                        "2. Add jittered TTLs (`±15%`) to spread expiry spikes.\n\n"
                        "```python\n"
                        "async with singleflight.lock(cache_key):\n"
                        "    return await refresh_and_store(cache_key)\n"
                        "```"
                    ),
                    model="gpt-6-2-thinking",
                    effort="standard",
                )
                await _load_rich_chat(
                    app,
                    app.workspace.panes[p1_id],
                    seeded["c_claude"],
                    prompt_text="Compare bounded asyncio.Queue vs Semaphore for stream consumers.",
                    reply_text=(
                        "- **`asyncio.Queue(maxsize)`**: decouples producer and consumer rates.\n"
                        "- **`asyncio.Semaphore`**: bounds in-flight tasks without buffering."
                    ),
                    model="claude-sonnet-5-5",
                    effort="medium",
                )
                await _load_rich_chat(
                    app,
                    app.workspace.panes[p2_id],
                    seeded["c_gem"],
                    prompt_text="Best PRAGMA settings for concurrent local TUI reads and writes?",
                    reply_text=(
                        "- `PRAGMA journal_mode = WAL;`\n"
                        "- `PRAGMA synchronous = NORMAL;`\n"
                        "- `PRAGMA busy_timeout = 5000;`"
                    ),
                    model="gemini-neon",
                    effort="standard",
                )
                app.workspace.focused_id = p0_id
                app.sync_ui()
                await pilot.pause(0.1)
                _export_png(app, OUT_DIR / "split-3-panes.png", title="SiopeChat — Split Panes")

                # Close extra panes back to single pane for scenes 3 & 4
                for pid in (p2_id, p1_id):
                    app.workspace.focused_id = pid
                    await app.close_focused_pane()
                app.workspace.focused_id = p0_id
                await app._precompute_pane_turns_offthread(
                    app.workspace.focused, app.workspace.focused.messages
                )
                app.sync_ui()
                await pilot.pause(0.1)

                # 3. Model picker open while a chat is active
                await execute_command(app, "/model")
                await pilot.pause(0.1)
                _export_png(app, OUT_DIR / "model-picker.png", title="SiopeChat — Model Picker")
                app.picker.show_model(None)
                await pilot.pause(0.05)

                # 4. Live streaming bar with tok/s, sparkline, and active streaming reply
                pane = app.workspace.focused
                pane.messages.append(
                    MessageRecord(
                        id="stream_u1",
                        chat_id=pane.chat_id or "c",
                        ordinal=2,
                        role="user",
                        text="How does SiopeChat keep terminal rendering smooth during fast streams?",
                        parts=(
                            PartRecord(
                                id="u1_t",
                                kind="text",
                                text="How does SiopeChat keep terminal rendering smooth during fast streams?",
                            ),
                        ),
                        model="gpt-6-2-thinking",
                        effort="standard",
                    )
                )
                pane.streaming = True
                pane.live_thinking = "Checking lock-free ring buffer vs bounded queue tradeoffs…"
                pane.live_text = (
                    "For high-throughput local streams, pair **WAL mode** with an "
                    "in-memory delta buffer so the UI only repaints at ~22 Hz:\n\n"
                    "- Batch small token deltas every 45 ms.\n"
                    "- Flush immediately on `completed` or cancellation."
                )
                pane.live_tok_s = 74.2
                pane.live_duration = 1.8
                pane.live_spark = [18.0, 32.0, 46.0, 58.0, 65.0, 72.0, 74.2]
                app._frame_idx = 3
                app.sync_ui()
                await pilot.pause(0.1)
                _export_png(app, OUT_DIR / "streaming-speed.png", title="SiopeChat — Streaming")

    _export_social_preview(OUT_DIR / "split-3-panes.png", OUT_DIR / "social-preview.png")


def _export_social_preview(shot_png: Path, out_png: Path) -> None:
    """Compose a crisp 1280x640 GitHub social preview embedding `shot_png`."""
    rsvg = shutil.which("rsvg-convert")
    if not rsvg or not shot_png.is_file():
        return
    img_b64 = base64.b64encode(shot_png.read_bytes()).decode("ascii")
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="640" viewBox="0 0 1280 640">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#13111a"/>
      <stop offset="60%" stop-color="#1a1626"/>
      <stop offset="100%" stop-color="#231b35"/>
    </linearGradient>
    <radialGradient id="glow" cx="0.20" cy="0.35" r="0.55">
      <stop offset="0%" stop-color="#a855f7" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#a855f7" stop-opacity="0"/>
    </radialGradient>
    <clipPath id="shotClip">
      <rect x="472" y="80" width="768" height="480" rx="12" ry="12"/>
    </clipPath>
    <filter id="shadow" x="-8%" y="-8%" width="116%" height="120%">
      <feDropShadow dx="0" dy="16" stdDeviation="20" flood-color="#000000" flood-opacity="0.55"/>
    </filter>
  </defs>
  <rect width="1280" height="640" fill="url(#bg)"/>
  <rect width="1280" height="640" fill="url(#glow)"/>
  <text x="46" y="196" font-family="Inter, DejaVu Sans, sans-serif" font-size="60" font-weight="800" fill="#e9d5ff" letter-spacing="-1.5">SiopeChat</text>
  <text x="48" y="242" font-family="JetBrains Mono, DejaVu Sans Mono, monospace" font-size="18" font-weight="600" fill="#c084fc">ChatGPT · Gemini · Claude · Grok</text>
  <text x="48" y="306" font-family="Inter, DejaVu Sans, sans-serif" font-size="21" fill="#d4d4d8">Keyboard-first split-pane terminal</text>
  <text x="48" y="338" font-family="Inter, DejaVu Sans, sans-serif" font-size="21" fill="#d4d4d8">workspace for all your web AI chats.</text>
  <rect x="48" y="388" width="148" height="36" rx="8" fill="#2a223d" stroke="#7e22ce" stroke-width="1.2"/>
  <text x="122" y="411" text-anchor="middle" font-family="JetBrains Mono, DejaVu Sans Mono, monospace" font-size="13.5" fill="#e9d5ff">Up to 10 Panes</text>
  <rect x="208" y="388" width="148" height="36" rx="8" fill="#2a223d" stroke="#7e22ce" stroke-width="1.2"/>
  <text x="282" y="411" text-anchor="middle" font-family="JetBrains Mono, DejaVu Sans Mono, monospace" font-size="13.5" fill="#e9d5ff">Multi-Account</text>
  <rect x="48" y="436" width="148" height="36" rx="8" fill="#2a223d" stroke="#7e22ce" stroke-width="1.2"/>
  <text x="122" y="459" text-anchor="middle" font-family="JetBrains Mono, DejaVu Sans Mono, monospace" font-size="13.5" fill="#e9d5ff">No API Keys</text>
  <rect x="208" y="436" width="148" height="36" rx="8" fill="#2a223d" stroke="#7e22ce" stroke-width="1.2"/>
  <text x="282" y="459" text-anchor="middle" font-family="JetBrains Mono, DejaVu Sans Mono, monospace" font-size="13.5" fill="#e9d5ff">SQLite WAL</text>
  <text x="48" y="538" font-family="JetBrains Mono, DejaVu Sans Mono, monospace" font-size="16" fill="#9ca3af">uv tool install siopechat</text>
  <g filter="url(#shadow)">
    <rect x="472" y="80" width="768" height="480" rx="12" ry="12" fill="#1e1e1e"/>
    <image x="472" y="80" width="768" height="480" preserveAspectRatio="xMidYMid meet" clip-path="url(#shotClip)" href="data:image/png;base64,{img_b64}"/>
    <rect x="472" y="80" width="768" height="480" rx="12" ry="12" fill="none" stroke="#a855f7" stroke-opacity="0.45" stroke-width="1.5"/>
  </g>
</svg>"""
    with tempfile.NamedTemporaryFile("w", suffix=".svg", encoding="utf-8", delete=False) as tf:
        tf.write(svg)
        svg_path = Path(tf.name)
    try:
        subprocess.run(
            [rsvg, "-w", "1280", "-h", "640", "-o", str(out_png), str(svg_path)], check=True
        )
    finally:
        svg_path.unlink(missing_ok=True)


if __name__ == "__main__":
    asyncio.run(generate_all())
    print(f"Generated screenshots in {OUT_DIR}")
