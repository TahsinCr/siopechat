"""Regression tests covering all audit findings fixed in chatgpt-web."""

from __future__ import annotations

import asyncio
import inspect
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from siopechat_backend import SiopeBackend, StreamUpdate, WebAIProviderType
from textual.widgets import TextArea

from tests.fakes import FakeProviderRegistry
from tui.app import SiopeApp
from tui.commands.handlers import execute_command
from tui.state import StreamManager
from tui.theme import DEFAULT_THEME, get_theme
from tui.widgets.composer import ComposerWidget


class ChatGptWebAuditRegressionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_chat_stream_updates_do_not_leak_after_pane_switches_chat(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "tok"}
                )
                other = await backend.chats.create(acc.key, title="Other Chat")
                async for _ in backend.messages.send(other.id, "other hello"):
                    pass

                gate = asyncio.Event()
                started = asyncio.Event()
                orig_send = backend.messages.send

                async def _gated_send(chat_id: str, prompt: str, **kwargs: object):
                    started.set()
                    await gate.wait()
                    async for upd in orig_send(chat_id, prompt, **kwargs):
                        yield upd

                backend.messages.send = _gated_send  # type: ignore[method-assign]

                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    pane.account_key = acc.key
                    pane.chat_id = None
                    pane.messages.clear()

                    await app.stream.send_prompt(pane, "new chat secret")
                    await asyncio.wait_for(started.wait(), timeout=2.0)

                    # User switches the same pane to `other` before stream emits text
                    await app.session.load_chat_into_pane(pane.pane_id, other.id)
                    if pane.loading_task is not None:
                        await pane.loading_task
                    self.assertEqual(pane.chat_id, other.id)

                    gate.set()
                    await asyncio.sleep(0.05)
                    await pilot.pause()

                    self.assertEqual(pane.chat_id, other.id)
                    texts = [m.text for m in pane.messages]
                    self.assertFalse(any("new chat secret" in t for t in texts))
                    self.assertEqual(pane.live_text, "")
                    self.assertEqual(pane.pending_live_text, "")

    async def test_cancelled_queued_send_does_not_invoke_stream_factory(self) -> None:
        mgr = StreamManager()
        first_started = asyncio.Event()
        first_release = asyncio.Event()
        second_called = False

        async def _first():
            first_started.set()
            await first_release.wait()
            yield StreamUpdate(kind="completed", chat_id="c1")

        async def _second():
            nonlocal second_called
            second_called = True
            yield StreamUpdate(kind="completed", chat_id="c1")

        async def _noop(*_args: object, **_kwargs: object) -> None:
            return None

        mgr.start_stream("c1", _first, on_update=_noop, on_done=_noop, on_error=_noop)
        await asyncio.wait_for(first_started.wait(), timeout=2.0)

        mgr.start_stream("c1", _second, on_update=_noop, on_done=_noop, on_error=_noop)
        queued_task = mgr._tasks["c1"]
        await asyncio.sleep(0)
        queued_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await queued_task

        first_release.set()
        await mgr.cancel_all()
        self.assertFalse(second_called)

    async def test_empty_text_replace_clears_streamed_text(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "tok"}
                )
                chat = await backend.chats.create(acc.key, title="Replace Empty")
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    await app.session.load_chat_into_pane(pane.pane_id, chat.id)
                    if pane.loading_task is not None:
                        await pane.loading_task

                    hold = asyncio.Event()
                    replaced = asyncio.Event()

                    async def _stream():
                        yield StreamUpdate(kind="text_delta", chat_id=chat.id, delta="old text")
                        yield StreamUpdate(kind="text_replace", chat_id=chat.id, text="")
                        replaced.set()
                        await hold.wait()

                    app.stream.start_turn_stream(pane, _stream)
                    await asyncio.wait_for(replaced.wait(), timeout=2.0)
                    await asyncio.sleep(0.02)
                    self.assertEqual(pane.live_text, "")
                    self.assertEqual(pane.pending_live_text, "")
                    hold.set()
                    await asyncio.sleep(0.02)

    async def test_startup_honors_settings_and_sync_failure_toast_is_visible(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "tok"}
                )
                await backend.settings.update(
                    auto_sync_chats=False,
                    check_updates_on_start=False,
                )
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    with (
                        patch.object(
                            app.session, "check_update_on_startup", new=AsyncMock()
                        ) as chk_upd,
                        patch.object(
                            app.session, "run_background_sync", new=AsyncMock()
                        ) as bg_sync,
                    ):
                        await app.session.startup_catalogs_and_sync()
                        await asyncio.sleep(0.02)
                        chk_upd.assert_not_awaited()
                        bg_sync.assert_not_awaited()

                    with patch.object(
                        backend, "sync_all", side_effect=RuntimeError("network offline")
                    ):
                        await app.session.run_background_sync(account_key=None, notify=True)
                        toast = str(app.status_bar._toast)
                        self.assertIn("Sync failed", toast)
                        self.assertNotIn("up to date", toast)

    def test_composer_handles_textarea_without_highlight_cursor_line(self) -> None:
        orig_sig = inspect.signature(TextArea.__init__)
        params = [p for name, p in orig_sig.parameters.items() if name != "highlight_cursor_line"]
        trimmed_sig = orig_sig.replace(parameters=params)

        def _fake_sig(obj: object) -> inspect.Signature:
            if obj is TextArea.__init__:
                return trimmed_sig
            return inspect.signature(obj)  # type: ignore[arg-type]

        orig_init = TextArea.__init__
        seen_kwargs: dict[str, object] = {}

        def _capture_init(self_ta: TextArea, text: str = "", **kwargs: object) -> None:
            seen_kwargs.update(kwargs)
            orig_init(self_ta, text, **kwargs)  # type: ignore[arg-type]

        with (
            patch("tui.widgets.composer.inspect.signature", side_effect=_fake_sig),
            patch.object(TextArea, "__init__", _capture_init),
        ):
            widget = ComposerWidget(
                theme=get_theme(DEFAULT_THEME),
                capabilities_fn=lambda: (),
                picker_open_fn=lambda: False,
                on_picker_key=lambda _k: False,
                on_copy_key=lambda: None,
                on_tab_fallback=lambda _f: False,
            )
            self.assertIsNotNone(widget)
            self.assertNotIn("highlight_cursor_line", seen_kwargs)

    async def test_update_apply_kills_subprocess_on_timeout(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    fake_info = SimpleNamespace(
                        current_version="1.0.0",
                        latest_version="2.0.0",
                        update_available=True,
                        install_method="uv_tool",
                        upgrade_command="uv tool upgrade siopechat",
                        release_url=None,
                        error=None,
                    )
                    killed = False

                    class _FakeProc:
                        returncode: int | None = None

                        async def communicate(self) -> tuple[bytes, bytes]:
                            raise TimeoutError

                        def kill(self) -> None:
                            nonlocal killed
                            killed = True
                            self.returncode = -9

                        async def wait(self) -> int:
                            return -9

                    fake_proc = _FakeProc()

                    async def _fake_wait_for(awaitable: object, timeout: float = 0.0):
                        del timeout
                        return await awaitable  # type: ignore[misc]

                    with (
                        patch.object(backend.updater, "check_update", return_value=fake_info),
                        patch.object(backend.updater, "can_self_upgrade", return_value=True),
                        patch(
                            "tui.commands.handlers.system.asyncio.create_subprocess_exec",
                            new=AsyncMock(return_value=fake_proc),
                        ),
                        patch(
                            "tui.commands.handlers.system.asyncio.wait_for",
                            side_effect=_fake_wait_for,
                        ),
                    ):
                        await execute_command(app, "/update apply")
                    self.assertTrue(killed)
                    self.assertIn("timed out", str(app.status_bar._toast))

    def test_siopechat_sh_pty_enables_kitty_and_sets_portable_root(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX PTY only")
        import pty
        import select

        repo_root = Path(__file__).resolve().parent.parent
        sh_path = repo_root / "siopechat.sh"
        with tempfile.TemporaryDirectory() as tmp:
            master, slave = pty.openpty()
            env = {
                k: v
                for k, v in os.environ.items()
                if k
                not in {"SIOPECHAT_HOME", "SIOPECHAT_PORTABLE_ROOT", "TEXTUAL_DISABLE_KITTY_KEY"}
            }
            env["TERM"] = "xterm-256color"
            env["SIOPECHAT_HOME"] = tmp
            env["SIOPECHAT_NO_UPDATE_CHECK"] = "1"
            proc = subprocess.Popen(
                [str(sh_path)],
                cwd=tmp,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
                close_fds=True,
            )
            os.close(slave)
            out = b""
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    r, _, _ = select.select([master], [], [], 0.2)
                    if r:
                        out += os.read(master, 4096)
                        if b"\x1b[>25u" in out or b"\x1b[>1u" in out:
                            break
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                os.close(master)
            self.assertTrue(b"\x1b[>25u" in out or b"\x1b[>1u" in out, out[:250])

            # Verify real siopechat.sh exports SIOPECHAT_PORTABLE_ROOT=repo_root even from a foreign cwd
            fake_venv = Path(tmp) / "fake_venv" / "bin"
            fake_venv.mkdir(parents=True)
            fake_py = fake_venv / "python"
            fake_py.write_text(
                f"#!/bin/sh\nexec {repo_root / '.venv' / 'bin' / 'python'!s} -c "
                '"import sys; from pathlib import Path; '
                f"sys.path.insert(0, {str(repo_root / 'src')!r}); "
                "from siopechat_backend import AppPaths; "
                'print(AppPaths.resolve().data_dir)"\n',
                encoding="utf-8",
            )
            fake_py.chmod(0o755)
            probe_env = {
                k: v
                for k, v in os.environ.items()
                if k not in {"SIOPECHAT_HOME", "SIOPECHAT_PORTABLE", "SIOPECHAT_PORTABLE_ROOT"}
            }
            probe_env["SIOPECHAT_VENV"] = str(Path(tmp) / "fake_venv")
            resolved = subprocess.check_output(
                [str(sh_path)],
                cwd=tmp,
                env=probe_env,
                text=True,
            ).strip()
            self.assertEqual(resolved, str(repo_root.resolve() / ".siopechat" / "data"))

    async def test_auth_emits_sequential_localized_toasts_and_completion(self) -> None:
        from tui.lang import load_language

        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    app.lang = load_language("tr")
                    toasts: list[str] = []
                    orig_notify = app.notify_toast

                    def _capture_toast(msg: str) -> None:
                        toasts.append(msg)
                        orig_notify(msg)

                    async def _fake_auth(
                        prov: str = "all", *, browser: str | None = None, profile: str | None = None
                    ) -> dict[str, object]:
                        del browser, profile
                        self.assertEqual(prov, "all")
                        return {
                            "added": [SimpleNamespace(key="chatgpt:personal", provider="chatgpt")],
                            "updated": [SimpleNamespace(key="gemini:work", provider="gemini")],
                            "errors": [],
                        }

                    with (
                        patch.object(app, "notify_toast", side_effect=_capture_toast),
                        patch.object(backend.accounts, "auth_from_browser", side_effect=_fake_auth),
                        patch.object(app, "_refresh_accounts_cache", new=AsyncMock()),
                        patch(
                            "tui.commands.handlers.account.bind_pane_to_account", new=AsyncMock()
                        ),
                    ):
                        await execute_command(app, "/auth")

                    self.assertIn("ChatGPT bağlandı (chatgpt:personal).", toasts)
                    self.assertIn("Gemini oturumu güncellendi (gemini:work).", toasts)
                    self.assertLess(
                        toasts.index("ChatGPT bağlandı (chatgpt:personal)."),
                        toasts.index("Gemini oturumu güncellendi (gemini:work)."),
                    )
                    self.assertEqual(
                        toasts[-1],
                        "Tamamlandı: ChatGPT, Gemini bağlandı — 2 hesap (chatgpt:personal, gemini:work).",
                    )

    def test_status_bar_omits_orphan_provider_dot_without_label(self) -> None:
        from tui.lang import load_language
        from tui.state import PaneState
        from tui.theme import DEFAULT_THEME, get_theme
        from tui.widgets.status_bar import StatusBarWidget

        bar = StatusBarWidget(theme=get_theme(DEFAULT_THEME), lang=load_language("en"))
        pane = PaneState(
            pane_id="p1", created_seq=1, account_key="stale_key", provider="", model=None
        )
        with patch.object(bar, "update") as mock_update:
            bar.sync_status(pane, pane_count=1, focused_idx=1, width=80)
        rendered = mock_update.call_args.args[0].plain
        self.assertNotIn("●", rendered)

    def test_welcome_screen_encourages_auth_with_optional_parameters(self) -> None:
        from tui.lang import load_language
        from tui.mascot import MascotRenderer
        from tui.state import PaneState
        from tui.theme import DEFAULT_THEME, get_theme
        from tui.widgets.chat_renderer import build_welcome_lines

        for loc in ("en", "tr", "ru"):
            lang = load_language(loc)
            lines = build_welcome_lines(
                PaneState(pane_id="p1", created_seq=1),
                theme=get_theme(DEFAULT_THEME),
                lang=lang,
                mascot=MascotRenderer(),
                width=100,
                height=30,
                has_accounts=False,
                frame_idx=0,
            )
            joined = "\n".join(ln.plain for ln in lines)
            self.assertIn("/auth", joined)
            self.assertIn("[", joined)

    async def test_auth_reports_localized_locked_profile_guidance(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from tui.commands.handlers.account import _h_auth
        from tui.lang import load_language
        from tui.state import PaneState

        for loc in ("en", "tr", "ru"):
            lang = load_language(loc)
            toasts: list[str] = []
            app = SimpleNamespace(
                lang=lang,
                is_headless=True,
                notify_toast=toasts.append,
                backend=SimpleNamespace(
                    accounts=SimpleNamespace(
                        auth_from_browser=AsyncMock(
                            return_value={
                                "added": [],
                                "updated": [],
                                "errors": [
                                    "chatgpt (Default): Access to profile file was denied; "
                                    "run the application as the profile owner"
                                ],
                            }
                        )
                    )
                ),
            )
            await _h_auth(app, PaneState(pane_id="p1", created_seq=1), "auth", [])
            self.assertEqual(toasts[-1], lang.t("auth_profile_locked"))


if __name__ == "__main__":
    unittest.main()
