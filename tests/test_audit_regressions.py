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

from siopechat_backend import (
    AccountInfo,
    BrowserAuthError,
    BrowserAuthReport,
    MessageRecord,
    StreamUpdate,
    SyncAccountResult,
)
from textual.widgets import TextArea

from tests.fakes import open_fake_backend
from tui.app import SiopeApp
from tui.commands.handlers import execute_command
from tui.state import StreamManager
from tui.theme import DEFAULT_THEME, get_theme
from tui.widgets.composer import ComposerWidget


class ChatGptWebAuditRegressionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_chat_stream_updates_do_not_leak_after_pane_switches_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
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

    async def test_cancelling_chat_stops_running_and_queued_streams(self) -> None:
        mgr = StreamManager()
        first_started = asyncio.Event()
        first_stopped = asyncio.Event()
        second_called = False

        async def _first():
            first_started.set()
            try:
                await asyncio.Future()
            finally:
                first_stopped.set()
            yield StreamUpdate(kind="completed", chat_id="c1")

        async def _second():
            nonlocal second_called
            second_called = True
            yield StreamUpdate(kind="completed", chat_id="c1")

        async def _noop(*_args: object, **_kwargs: object) -> None:
            return None

        mgr.start_stream("pane_1", _first, on_update=_noop, on_done=_noop, on_error=_noop)
        await asyncio.wait_for(first_started.wait(), timeout=2.0)

        mgr.bind_chat("pane_1", "c1")
        mgr.start_stream("c1", _second, on_update=_noop, on_done=_noop, on_error=_noop)
        await asyncio.sleep(0)
        await asyncio.wait_for(mgr.cancel_stream("c1"), timeout=2.0)
        stopped = first_stopped.is_set()
        await mgr.cancel_all()
        self.assertTrue(stopped)
        self.assertFalse(second_called)

    async def test_empty_text_replace_clears_streamed_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                acc = await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
                )
                chat = await backend.chats.create(acc.key, title="Replace Empty")
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    pane = app.workspace.focused
                    await app.session.load_chat_into_pane(pane.pane_id, chat.id)
                    if pane.loading_task is not None:
                        await pane.loading_task
                    pane.messages = [MessageRecord("u1", chat.id, 0, "user", "Prompt")]

                    hold = asyncio.Event()
                    rendered: list[str] = []
                    replaced = asyncio.Event()

                    async def _stream():
                        yield StreamUpdate(kind="text_delta", chat_id=chat.id, delta="old text")
                        view = app.grid.pane_views[pane.pane_id]
                        rendered.append(view._body.render().plain)
                        yield StreamUpdate(kind="text_delta", chat_id=chat.id, delta=" retained")
                        yield StreamUpdate(kind="text_end", chat_id=chat.id)
                        rendered.append(view._body.render().plain)
                        with (
                            patch.object(app, "sync_ui") as redraw,
                            patch("tui.controllers.stream.time", monotonic=lambda: 100.0),
                        ):
                            for step in range(1000):
                                yield StreamUpdate(
                                    kind="text_replace", chat_id=chat.id, text=str(step)
                                )
                            rendered.append(str(redraw.call_count))
                            rendered.append(pane.live_text)
                        yield StreamUpdate(kind="text_replace", chat_id=chat.id, text="")
                        replaced.set()
                        await hold.wait()

                    app.stream.start_turn_stream(pane, _stream)
                    await asyncio.wait_for(replaced.wait(), timeout=2.0)
                    self.assertIn("old text", rendered[0])
                    self.assertIn("old text retained", rendered[1])
                    self.assertLessEqual(int(rendered[2]), 1)
                    self.assertEqual(rendered[3], "999")
                    self.assertEqual(pane.live_text, "")
                    self.assertEqual(pane.pending_live_text, "")
                    hold.set()
                    await asyncio.sleep(0.02)

    async def test_startup_honors_settings_and_sync_failure_toast_is_visible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                await backend.accounts.import_cookies(
                    "chatgpt", [{"name": "session", "value": "tok"}]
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

                    partial = SyncAccountResult(models_synced=1, errors={"projects": "offline"})
                    with patch.object(backend, "sync_all", return_value={"local": partial}):
                        await app.session.run_background_sync(notify=True)
                        self.assertIn("Sync incomplete (projects)", str(app.status_bar._toast))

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
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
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
                        await execute_command(app, "/update")
                        if app._update_task is not None:
                            await app._update_task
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

        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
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
                        prov: str = "all",
                        *,
                        browser: str | None = None,
                        profile_id: str | None = None,
                    ) -> BrowserAuthReport:
                        del browser, profile_id
                        self.assertEqual(prov, "all")
                        return BrowserAuthReport(
                            added=(
                                AccountInfo(
                                    key="chatgpt:personal",
                                    provider="chatgpt",
                                    label="personal",
                                ),
                            ),
                            updated=(
                                AccountInfo(
                                    key="gemini:work",
                                    provider="gemini",
                                    label="work",
                                ),
                            ),
                            errors=(),
                        )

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
        left_side = rendered.split("ctrl+b", 1)[0]
        self.assertNotIn("●", left_side)
        self.assertTrue(rendered.rstrip().endswith("●"))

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

        # Welcome screen shows accent-bright `!new vX.Y.Z` next to current version when update is available
        lines_upd = build_welcome_lines(
            PaneState(pane_id="p1", created_seq=1),
            theme=get_theme(DEFAULT_THEME),
            lang=load_language("en"),
            mascot=MascotRenderer(),
            width=100,
            height=30,
            has_accounts=True,
            frame_idx=0,
            available_update_version="2.4.0",
        )
        self.assertTrue(any("!new v2.4.0" in ln.plain for ln in lines_upd))

    async def test_startup_update_check_localizes_toast_and_sets_welcome_version(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from tui.controllers.session import SessionController
        from tui.lang import load_language

        toasts: list[str] = []
        fake_app = SimpleNamespace(
            is_headless=False,
            lang=load_language("tr"),
            available_update_version=None,
            sync_ui=MagicMock(),
            notify_toast=toasts.append,
            backend=SimpleNamespace(
                updater=SimpleNamespace(
                    check_update=AsyncMock(
                        return_value=SimpleNamespace(update_available=True, latest_version="2.4.0")
                    )
                )
            ),
        )
        await SessionController(fake_app).check_update_on_startup()
        self.assertEqual(fake_app.available_update_version, "2.4.0")
        fake_app.sync_ui.assert_called_once()
        self.assertIn("Yeni sürüm mevcut: v2.4.0", toasts[-1])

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
                            return_value=BrowserAuthReport(
                                added=(),
                                updated=(),
                                errors=(
                                    BrowserAuthError(
                                        provider="chatgpt",
                                        code="profile_permission",
                                        message=(
                                            "chatgpt (Default): Access to profile file was denied; "
                                            "run the application as the profile owner"
                                        ),
                                        profile="Default",
                                    ),
                                ),
                            )
                        )
                    )
                ),
            )
            await _h_auth(app, PaneState(pane_id="p1", created_seq=1), "auth", [])
            self.assertEqual(toasts[-1], lang.t("auth_profile_locked"))

    async def test_auth_v20_decrypt_guidance_login_and_account_commands_contract(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from tui.commands.handlers.account import ACCOUNT_HANDLERS, _h_auth
        from tui.commands.handlers.system import _h_sync
        from tui.commands.registry import COMMAND_BY_NAME
        from tui.lang import load_language
        from tui.state import PaneState

        # Removed / renamed commands must not remain registered
        for removed in ("account-cookies", "account-remove", "account-auth", "account-logout"):
            self.assertNotIn(removed, COMMAND_BY_NAME)
            self.assertNotIn(removed, ACCOUNT_HANDLERS)
        for kept in (
            "account-delete",
            "account-verify",
            "account-update",
            "account-add",
        ):
            self.assertIn(kept, COMMAND_BY_NAME)
            self.assertIn(kept, ACCOUNT_HANDLERS)
        self.assertNotIn("account-sync", COMMAND_BY_NAME)
        self.assertNotIn("account-sync", ACCOUNT_HANDLERS)

        # v20 decryption error guides user to /auth login across all locales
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
                            return_value=BrowserAuthReport(
                                added=(),
                                updated=(),
                                errors=(
                                    BrowserAuthError(
                                        provider="chatgpt",
                                        code="decrypt_failed",
                                        message="chatgpt (Default): could not decrypt browser cookies",
                                        profile="Default",
                                    ),
                                ),
                            )
                        )
                    )
                ),
            )
            await _h_auth(app, PaneState(pane_id="p1", created_seq=1), "auth", [])
            self.assertEqual(toasts[-1], lang.t("auth_v20_decrypt_failed"))
            self.assertIn("/auth login", toasts[-1])

        # /auth login requires explicit single provider (rejects missing and 'all')
        lang_en = load_language("en")
        login_toasts: list[str] = []
        auth_login = AsyncMock(
            return_value=AccountInfo(
                key="chatgpt:chatgpt",
                provider="chatgpt",
                label="chatgpt",
            )
        )
        app_login = SimpleNamespace(
            lang=lang_en,
            is_headless=True,
            notify_toast=login_toasts.append,
            completion_cache=SimpleNamespace(
                invalidate=MagicMock(),
                get_accounts=AsyncMock(return_value=()),
                get_models=AsyncMock(return_value=()),
            ),
            _refresh_accounts_cache=AsyncMock(),
            _refresh_header_model=MagicMock(),
            sync_ui=MagicMock(),
            backend=SimpleNamespace(
                accounts=SimpleNamespace(auth_login=auth_login),
                models=SimpleNamespace(list=AsyncMock(return_value=())),
            ),
        )
        await _h_auth(app_login, PaneState(pane_id="p1", created_seq=1), "auth", ["login"])
        self.assertEqual(login_toasts[-1], lang_en.t("auth_login_usage"))
        await _h_auth(app_login, PaneState(pane_id="p1", created_seq=1), "auth", ["login", "all"])
        self.assertEqual(login_toasts[-1], lang_en.t("auth_login_usage"))
        auth_login.assert_not_awaited()

        await _h_auth(
            app_login, PaneState(pane_id="p1", created_seq=1), "auth", ["login", "chatgpt", "edge"]
        )
        auth_login.assert_awaited_once_with("chatgpt", browser="edge")

        # Partial /auth errors must still be surfaced even when another provider succeeds.
        partial_toasts: list[str] = []
        app_partial = SimpleNamespace(
            lang=lang_en,
            is_headless=True,
            notify_toast=partial_toasts.append,
            sync_ui=lambda: None,
            _refresh_accounts_cache=AsyncMock(),
            completion_cache=SimpleNamespace(
                invalidate=lambda *_: None,
                get_models=AsyncMock(return_value=()),
            ),
            backend=SimpleNamespace(
                accounts=SimpleNamespace(
                    auth_from_browser=AsyncMock(
                        return_value=BrowserAuthReport(
                            added=(
                                AccountInfo(
                                    key="chatgpt:main",
                                    provider="chatgpt",
                                    label="main",
                                ),
                            ),
                            updated=(),
                            errors=(
                                BrowserAuthError(
                                    provider="gemini",
                                    code="profile_locked",
                                    message="Gemini (Default): Chrome profile locked",
                                    profile="Default",
                                ),
                            ),
                        )
                    )
                ),
                models=SimpleNamespace(list=AsyncMock(return_value=())),
            ),
        )
        await _h_auth(app_partial, PaneState(pane_id="p1", created_seq=1), "auth", [])
        self.assertIn("Gemini (Default): Chrome profile locked", partial_toasts[-1])

        # Gemini model display titles strip leading "4 " prefix in CompletionCache.
        from tui.commands.completer.core import CompletionCache

        cache = CompletionCache()
        cache.set_models(
            "gemini:main",
            [
                SimpleNamespace(id="gemini-hydrogen", title="4 Hydrogen"),
                SimpleNamespace(id="gemini-neon", title="Neon"),
                SimpleNamespace(id="gpt-4o", title="4 GPT-4o"),
            ],
        )
        self.assertEqual(
            [m.title for m in cache.get_models_cached("gemini:main")],
            ["Hydrogen", "Neon", "4 GPT-4o"],
        )

        # /sync works both globally (no args) and for a specific account (/sync <account>)
        sync_toasts: list[str] = []
        run_sync = MagicMock()
        app_sync = SimpleNamespace(
            lang=lang_en,
            notify_toast=sync_toasts.append,
            run_background_sync_now=run_sync,
            backend=SimpleNamespace(),
            completion_cache=SimpleNamespace(
                get_accounts=AsyncMock(
                    return_value=(
                        SimpleNamespace(
                            key="chatgpt:main", provider="chatgpt", label="main", enabled=True
                        ),
                    )
                )
            ),
        )
        await _h_sync(app_sync, PaneState(pane_id="p1", created_seq=1), "sync", [])
        run_sync.assert_called_once_with(account_key=None, chat_id=None, notify=True)

        run_sync.reset_mock()
        await _h_sync(app_sync, PaneState(pane_id="p1", created_seq=1), "sync", ["main"])
        run_sync.assert_called_once_with(account_key="chatgpt:main", chat_id=None, notify=True)

    async def test_completion_cache_does_not_pin_empty_model_list(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from tui.commands.completer.core import CompletionCache

        cache = CompletionCache()
        calls = 0

        async def _fake_list(_account_key: str):
            nonlocal calls
            calls += 1
            if calls == 1:
                return ()
            return (SimpleNamespace(id="gpt-5", title="GPT-5", default_effort="medium"),)

        backend = SimpleNamespace(models=SimpleNamespace(list=AsyncMock(side_effect=_fake_list)))
        first = await cache.get_models(backend, "chatgpt:chatgpt", prefer_cache=False)
        self.assertEqual(first, ())
        second = await cache.get_models(backend, "chatgpt:chatgpt", prefer_cache=False)
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0].id, "gpt-5")

    def test_status_bar_resolves_provider_icon_from_account_key_when_provider_empty(self) -> None:
        from tui.lang import load_language
        from tui.state import PaneState
        from tui.theme import DEFAULT_THEME, PROVIDERS, get_theme
        from tui.widgets.status_bar import StatusBarWidget

        bar = StatusBarWidget(theme=get_theme(DEFAULT_THEME), lang=load_language("en"))
        pane = PaneState(
            pane_id="p1",
            created_seq=1,
            account_key="chatgpt:chatgpt",
            provider="",
            model="gpt-5",
        )
        with patch.object(bar, "update") as mock_update:
            bar.sync_status(pane, pane_count=1, focused_idx=1, width=80)
        rendered = mock_update.call_args.args[0].plain
        left_side = rendered.split("ctrl+b", 1)[0]
        self.assertIn(PROVIDERS["chatgpt"][0], left_side)
        self.assertNotIn("●", left_side)
        self.assertTrue(rendered.rstrip().endswith("●"))

    def test_stream_errors_are_localized_for_rate_limit_and_prompt_too_long(self) -> None:
        from types import SimpleNamespace

        from tui.controllers.stream import format_stream_error
        from tui.lang import load_language

        class RateLimited(Exception):
            def __init__(self, retry_after: float | None = None) -> None:
                super().__init__("rate limit")
                self.retry_after = retry_after

        class ChatRateLimit(Exception):
            pass

        class PromptTooLong(Exception):
            pass

        for loc, expected_chat, expected_prompt in (
            ("en", "/chat-new", "too long"),
            ("tr", "/chat-new", "çok uzun"),
            ("ru", "/chat-new", "длинный"),
        ):
            app = SimpleNamespace(lang=load_language(loc))
            self.assertIn("42", format_stream_error(app, RateLimited(42.0)))
            self.assertTrue(format_stream_error(app, RateLimited(None)))
            self.assertIn(expected_chat, format_stream_error(app, ChatRateLimit("hit")))
            self.assertIn(expected_prompt, format_stream_error(app, PromptTooLong("long")))

    def test_stream_update_error_events_show_localized_toast_and_clear_streaming(self) -> None:
        import json
        from pathlib import Path
        from types import SimpleNamespace

        from siopechat_backend import StreamUpdate

        from tui.controllers.stream import (
            StreamController,
            format_stream_error,
            format_stream_error_update,
        )
        from tui.lang import load_language
        from tui.state import PaneState, StreamManager

        class AccountAuthError(Exception):
            pass

        lang_dir = Path(__file__).resolve().parents[1] / "src" / "tui" / "lang"
        locales = sorted(lang_dir.glob("*.json"))
        self.assertGreaterEqual(len(locales), 24)
        for p in locales:
            data = json.loads(p.read_text(encoding="utf-8"))
            ui = data.get("ui", {})
            self.assertTrue(
                ui.get("toast_auth_expired"), f"missing ui.toast_auth_expired in {p.name}"
            )
            self.assertIn(
                "{error}", ui.get("toast_stream_error", ""), f"missing placeholder in {p.name}"
            )

        app_tr = SimpleNamespace(lang=load_language("tr"))
        self.assertIn("/auth", format_stream_error(app_tr, AccountAuthError("expired")))
        self.assertIn("Akış hatası: boom", format_stream_error(app_tr, RuntimeError("boom")))
        self.assertIn(
            "/auth",
            format_stream_error_update(
                app_tr,
                StreamUpdate(
                    kind="error",
                    chat_id="c1",
                    error="SNlM0e missing",
                    metadata={"error_code": "auth_error"},
                ),
            ),
        )
        self.assertIn(
            "/chat-new",
            format_stream_error_update(
                app_tr,
                StreamUpdate(
                    kind="rate_limited", chat_id="c1", metadata={"error_code": "chat_rate_limit"}
                ),
            ),
        )
        self.assertIn(
            "15",
            format_stream_error_update(
                app_tr,
                StreamUpdate(kind="rate_limited", chat_id="c1", metadata={"retry_after": 15.0}),
            ),
        )
        self.assertIn(
            "Akış hatası: boom",
            format_stream_error_update(
                app_tr,
                StreamUpdate(
                    kind="error",
                    chat_id="c1",
                    error="boom",
                    metadata={"error_code": "backend_error"},
                ),
            ),
        )

        toasts: list[str] = []
        pane = PaneState(pane_id="p1", created_seq=1, chat_id="c1")
        streams = StreamManager()

        class _FakeApp:
            lang = load_language("tr")

            def __init__(self) -> None:
                self.workspace = SimpleNamespace(panes={"p1": pane})
                self.streams = streams
                self.backend = SimpleNamespace(
                    chats=SimpleNamespace(sync_chat=self._noop, evict=self._noop)
                )

            async def _noop(self, *_a, **_kw) -> None:
                return None

            def _pane_for_chat(self, cid: str):
                return pane if pane.chat_id == cid else None

            def notify_toast(self, msg: str) -> None:
                toasts.append(msg)

            def sync_ui(self, **_kw) -> None:
                return None

            def _spawn_bg(self, coro) -> None:
                coro.close()

        async def _run() -> None:
            ctrl = StreamController(_FakeApp())

            async def _err_gen():
                yield StreamUpdate(
                    kind="error",
                    chat_id="c1",
                    error="Gemini session expired",
                    metadata={"error_code": "auth_error"},
                )

            ctrl.start_turn_stream(pane, _err_gen)
            await asyncio.sleep(0.05)
            await streams.cancel_all()

        import asyncio

        asyncio.run(_run())
        self.assertFalse(pane.streaming)
        self.assertTrue(toasts and "/auth" in toasts[0], f"unexpected toasts: {toasts}")

    def test_shortcut_manager_migrates_legacy_aliases_and_prunes_unknown_actions(self) -> None:
        from tui.shortcuts import ShortcutManager

        mgr = ShortcutManager.from_settings_extra(
            {
                "shortcuts": {
                    "split-h": "ctrl+x h",
                    "split-v": "ctrl+x \\",
                    "details": "ctrl+r",
                    "settings": "ctrl+,",
                    "nonexistent-action": "ctrl+x z",
                }
            }
        )
        # Renamed legacy split actions migrate cleanly to panel-split-*
        self.assertEqual(mgr.action_for_key("ctrl+x h"), "panel-split-h")
        self.assertEqual(mgr.action_for_key("ctrl+x backslash"), "panel-split-v")
        # Removed/unknown actions are dropped and never evict valid defaults like collapse-prompts
        self.assertEqual(mgr.action_for_key("ctrl+r"), "collapse-prompts")
        self.assertIsNone(mgr.action_for_key("ctrl+,"))
        self.assertIsNone(mgr.action_for_key("ctrl+x z"))
        saved = mgr.to_settings_dict()
        for stale in ("split-h", "split-v", "details", "settings", "nonexistent-action"):
            self.assertNotIn(stale, saved)

    async def test_clipboard_paste_reads_os_normalizes_crlf_and_works_unfocused(self) -> None:
        from textual import events

        from tui.controllers.actions import ActionsController

        self.assertEqual(
            ActionsController.clipboard_read_command(
                platform="darwin", which_fn=lambda name: f"/usr/bin/{name}"
            ),
            (["pbpaste"], "utf-8"),
        )
        win_cmd = ActionsController.clipboard_read_command(
            platform="win32",
            which_fn=lambda name: "C:/pwsh.exe" if name == "pwsh" else None,
        )
        self.assertIsNotNone(win_cmd)
        assert win_cmd is not None
        self.assertEqual(win_cmd[0][0], "C:/pwsh.exe")
        self.assertIn("Get-Clipboard -Raw", win_cmd[0][-1])

        with patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}, clear=True):
            self.assertEqual(
                ActionsController.clipboard_read_command(
                    platform="linux",
                    which_fn=lambda name: "/usr/bin/wl-paste" if name == "wl-paste" else None,
                ),
                (["wl-paste", "--no-newline"], "utf-8"),
            )
        with patch.dict("os.environ", {"DISPLAY": ":0"}, clear=True):
            self.assertEqual(
                ActionsController.clipboard_read_command(
                    platform="linux",
                    which_fn=lambda name: "/usr/bin/xclip" if name == "xclip" else None,
                ),
                (["xclip", "-o", "-selection", "clipboard"], "utf-8"),
            )

        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                app = SiopeApp(backend=backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(100, 30)) as pilot:
                        await pilot.pause(0.05)
                        # Welcome screen: unfocus composer, then paste via Ctrl+V and Paste event
                        app.set_focus(None)
                        app.copy_to_clipboard("hello\r\nworld")
                        await pilot.press("ctrl+v")
                        await pilot.pause(0.05)
                        self.assertEqual(app.composer.text, "hello\nworld")
                        self.assertTrue(app.composer.has_focus)

                        # Paste into middle of existing text without corrupting neighbors
                        app.composer.set_cursor_from_offset(5)
                        app.composer.paste_text(" dear\r")
                        self.assertEqual(app.composer.text, "hello dear\n\nworld")
                        self.assertNotIn("\r", app.composer.text)

                        # Unfocused bracketed Paste event routes to composer cleanly
                        app.composer.load_text("")
                        app.set_focus(None)
                        app.post_message(events.Paste("alpha\r\nbeta"))
                        await pilot.pause(0.05)
                        self.assertEqual(app.composer.text, "alpha\nbeta")
                        self.assertTrue(app.composer.has_focus)

    async def test_temp_chat_merge_deduplicates_matching_ordinal_and_role(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                app = SiopeApp(backend=backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(100, 30)) as pilot:
                        await pilot.pause(0.05)
                        pane = app.workspace.focused
                        pane.temporary = True
                        pane.messages.clear()

                        first = MessageRecord(
                            id="gen-uuid-1",
                            chat_id="tmp-1",
                            ordinal=1,
                            role="assistant",
                            text="Selam!",
                        )
                        second = MessageRecord(
                            id="r_1:model",
                            chat_id="tmp-1",
                            ordinal=1,
                            role="assistant",
                            text="Selam!",
                        )
                        app.stream.merge_completed_message(pane, first)
                        app.stream.merge_completed_message(pane, second)
                        self.assertEqual(len(pane.messages), 1)
                        self.assertEqual(pane.messages[0].id, "r_1:model")


if __name__ == "__main__":
    unittest.main()
