"""Tests for 2D split panes (max 10), min-size eviction, sidebar, background streams, and session restore."""

from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from rich.console import Console
from siopechat_backend import (
    ChatWindow,
    EventNames,
    MessageRecord,
    SiopeBackend,
    WebAIProviderType,
)

from tests.fakes import FakeProviderRegistry
from tui.app import SiopeApp
from tui.mascot import MascotRenderer
from tui.state import SessionLayoutStore, WorkspaceManager


class LayoutAndSidebarTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_layout_survives_failed_write_and_invalid_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "layout.json"
            store = SessionLayoutStore(path)
            workspace = WorkspaceManager()
            store.save(workspace, sidebar_open=False)
            original = path.read_bytes()
            with patch.object(Path, "replace", side_effect=OSError("fixture write failure")):
                with self.assertRaises(OSError):
                    store.save(workspace, sidebar_open=True)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])

            async with SiopeBackend.open(tmp) as backend:
                app = SiopeApp(backend)
                app.layout_store = store
                self.assertTrue(await app.session.restore_session_layout())
                workspace = app.workspace
                path.write_text(
                    '{"version":1,"root":{"kind":"leaf","pane_id":"pane_1"},'
                    '"panes":{"pane_1":{"created_seq":"invalid"}}}',
                    encoding="utf-8",
                )
                self.assertFalse(await app.session.restore_session_layout())
                self.assertIs(app.workspace, workspace)

    async def test_local_history_is_rendered_while_model_catalog_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                account = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                chat = await backend.chats.create(account.key)
                messages = (MessageRecord("msg", chat.id, 0, "user", "Archived prompt"),)
                await backend.chats.save_messages(chat.id, list(messages))
                app = SiopeApp(backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(120, 32)):
                        pane = app.workspace.focused
                        pane.apply_summary(chat)
                        pane.loading_source = "db"
                        started, release = asyncio.Event(), asyncio.Event()

                        async def models(_account_key: str):
                            started.set()
                            await release.wait()
                            return ()

                        window = ChatWindow(chat, messages, False, 0, 0, True)
                        with patch.object(backend.models, "list", side_effect=models):
                            opening = asyncio.create_task(
                                app._apply_loaded_window(pane, chat.id, window)
                            )
                            try:
                                await asyncio.wait_for(started.wait(), timeout=4)
                                self.assertIsNone(pane.loading_source)
                                body = app.grid.pane_views[pane.pane_id]._body
                                self.assertIn("Archived prompt", body.render().plain)
                            finally:
                                release.set()
                                await opening

    async def test_stream_reuses_history_and_renders_same_length_replacements(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp) as backend:
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 32)):
                    if app._tick_timer is not None:
                        app._tick_timer.pause()
                    pane = app.workspace.focused
                    view = app.grid.pane_views[pane.pane_id]
                    pane.chat_id = "fixture"
                    pane.messages = [
                        MessageRecord("p0", "fixture", 0, "user", "Old question"),
                        MessageRecord("a0", "fixture", 1, "assistant", "Old answer"),
                        MessageRecord("p1", "fixture", 2, "user", "New question"),
                    ]
                    pane.streaming = True
                    pane.live_text = "first"
                    app.sync_ui()
                    history_start = view._last_turn_offsets[0]
                    unchanged_line = view._body._lines[history_start]
                    prompt_start = view._last_turn_offsets[-1]
                    prompt_line = view._body._lines[prompt_start]

                    pane.live_text = "other"
                    app.sync_ui(pane_id=pane.pane_id)
                    self.assertIs(view._body._lines[history_start], unchanged_line)
                    self.assertIs(view._body._lines[prompt_start], prompt_line)
                    self.assertIn("other", view._body.render().plain)
                    self.assertNotIn("first", view._body.render().plain)

                    pane.messages[1] = replace(pane.messages[1], text="New answer")
                    app.sync_ui()
                    self.assertIn("New answer", view._body.render().plain)
                    self.assertNotIn("Old answer", view._body.render().plain)

                    pane.messages[-1] = replace(pane.messages[-1], text="New wording")
                    app.sync_ui()
                    self.assertIn("New wording", view._body.render().plain)
                    self.assertNotIn("New question", view._body.render().plain)

    async def test_workspace_split_limits_and_newest_first_eviction(self) -> None:
        mgr = WorkspaceManager()
        # 10 panes cap enforcement on large screen
        for i in range(9):
            pane, err = mgr.split("h" if i % 2 == 0 else "v", 1280, 400)
            self.assertIsNotNone(pane, err)
        self.assertEqual(len(mgr.panes), 10)
        eleventh, err = mgr.split("h", 1280, 400)
        self.assertIsNone(eleventh)
        self.assertIn("10", err)

        # Cramping workspace shrinks newest-opened panes down cleanly
        closed = mgr.enforce_bounds(80, 24)
        self.assertGreater(len(closed), 0)
        self.assertEqual(closed[0].created_seq, 10)

    async def test_app_split_sidebar_single_chat_background_stream_and_restore(self) -> None:
        registry = FakeProviderRegistry(stream_delay=0.02, wait_delay=0.02)
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT,
                    {"session": "tok"},
                    label="personal",
                )
                c1 = await backend.chats.create(acc.key, title="Alpha")
                c2 = await backend.chats.create(acc.key, title="Beta")

                app = SiopeApp(backend)
                async with app.run_test(size=(160, 48)) as pilot:
                    await pilot.pause()
                    # Native terminal background preserved & borderless composer matches tui_preview
                    self.assertEqual(app.screen.styles.background.ansi, -1)
                    self.assertEqual(app.composer.styles.background.ansi, -1)
                    self.assertEqual(repr(app.composer.styles.border), "Edges()")
                    await app.load_chat_into_pane(app.workspace.focused_id, c1.id)
                    await app.split_focused("h")
                    await pilot.pause()
                    self.assertEqual(len(app.workspace.panes), 2)

                    # Opening already-open c1 in pane 2 focuses pane 1 instead of duplicating
                    p2_id = app.workspace.focused_id
                    await app.load_chat_into_pane(p2_id, c1.id)
                    self.assertNotEqual(app.workspace.focused_id, p2_id)

                    # Focus pane 2 and open c2, start stream, then close pane 2 while streaming!
                    app.workspace.focused_id = p2_id
                    await app.load_chat_into_pane(p2_id, c2.id)
                    await app._send_prompt(app.workspace.focused, "Finish in background")
                    await app.close_focused_pane()
                    self.assertEqual(len(app.workspace.panes), 1)

                    # Toggle sidebar animatedly and let background stream finish saving to SQLite
                    await app.action_toggle_sidebar()
                    self.assertTrue(app.sidebar.is_open)
                    msgs = ()
                    for _ in range(40):
                        msgs = await backend.chats.get_all_messages(c2.id)
                        if len(msgs) >= 2:
                            break
                        await asyncio.sleep(0.05)
                    self.assertEqual(len(msgs), 2)
                    self.assertIn("Finish in background", msgs[1].text)

                    # Rapid consecutive prompt send while prior verification tail is still finishing
                    await app._send_prompt(app.workspace.focused, "First rapid")
                    await app._send_prompt(app.workspace.focused, "Second rapid")
                    for _ in range(50):
                        alpha_msgs = await backend.chats.get_all_messages(c1.id)
                        if len(alpha_msgs) >= 4:
                            break
                        await asyncio.sleep(0.05)
                    self.assertEqual(len(alpha_msgs), 4)
                    self.assertIn("Second rapid", alpha_msgs[-1].text)

                    # Quit saves session layout excluding temporary chats
                    await app.split_focused("h")
                    tmp_chat = await backend.chats.create(acc.key, title="Secret", temporary=True)
                    await app.load_chat_into_pane(app.workspace.focused_id, tmp_chat.id)
                    await app.action_quit()

                # Fresh SiopeApp restores non-temporary c1 pane but NOT temporary Secret pane chat_id
                restored_app = SiopeApp(backend)
                async with restored_app.run_test(size=(160, 48)) as pilot:
                    await pilot.pause()
                    restored_cids = [p.chat_id for p in restored_app.workspace.panes.values()]
                    self.assertIn(c1.id, restored_cids)
                    self.assertNotIn(tmp_chat.id, restored_cids)
                    self.assertTrue(restored_app.sidebar.is_open)

    async def test_native_ansi_bg_no_account_bar_centering_selection_and_mascot(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 32)) as pilot:
                    await pilot.pause()

                    # 1. ANSI-default screen background lets the terminal choose its default color.
                    upd = app.screen._compositor.render_update(full=True, screen_stack=[app.screen])
                    buf = io.StringIO()
                    Console(
                        file=buf,
                        color_system="truecolor",
                        force_terminal=True,
                        width=120,
                        height=32,
                    ).print(upd)
                    ansi_out = buf.getvalue()
                    self.assertEqual(app.screen.styles.background.ansi, -1)
                    self.assertNotIn("48;2;12;12;12", ansi_out)

                    # 2. No accounts -> status bar must NOT print 'chatgpt' or fake provider
                    status_plain = str(app.status_bar.render())
                    self.assertNotIn("chatgpt", status_plain.lower())

                    # 3. Welcome screen mascot + info block is centered horizontally on 120-col screen
                    pane = app.grid.pane_views["pane_1"]
                    welcome_text = str(pane._body.render())
                    welcome_lines = welcome_text.splitlines()
                    siope_line = next(ln for ln in welcome_lines if "SiopeChat" in ln)
                    leading_spaces = len(siope_line) - len(siope_line.lstrip(" "))
                    self.assertGreaterEqual(leading_spaces, 16)

                    # 4. Mouse drag selection works on ChatPaneView text and Ctrl+C copies it
                    if app._tick_timer is not None:
                        app._tick_timer.pause()
                    target_row = next(i for i, ln in enumerate(welcome_lines) if "SiopeChat" in ln)
                    col_start = siope_line.index("SiopeChat")
                    await pilot.mouse_down(pane._body, offset=(col_start, target_row))
                    await pilot.hover(pane._body, offset=(col_start + 9, target_row))
                    await pilot.mouse_up(pane._body, offset=(col_start + 9, target_row))
                    await pilot.pause()
                    sel = app.screen.get_selected_text()
                    self.assertIsNotNone(sel)
                    assert sel is not None
                    self.assertIn("SiopeChat", sel)

                    copied: list[str] = []
                    app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
                    await pilot.press("ctrl+c")
                    await pilot.pause()
                    self.assertTrue(copied and "SiopeChat" in copied[-1])

                    # 5. Mascot binary sanity (51 frames, hero 34x15, compact 22x9)
                    mascot = MascotRenderer()
                    self.assertEqual(mascot.frame_count, 51)
                    self.assertEqual(mascot.dimensions("hero"), (34, 15))
                    self.assertEqual(mascot.dimensions("compact"), (22, 9))

    async def test_chat_switch_and_close_clear_turn_caches(self) -> None:
        from tui.commands.handlers import execute_command

        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                account = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                chat_a = await backend.chats.create(account.key, title="Chat A")
                msg_a = MessageRecord("a-u1", chat_a.id, 0, "user", "Alpha question")
                msg_a_ai = MessageRecord("a-a1", chat_a.id, 1, "assistant", "Alpha answer")
                await backend.chats.save_messages(chat_a.id, [msg_a, msg_a_ai])

                chat_b = await backend.chats.create(account.key, title="Chat B")
                msg_b = MessageRecord("b-u1", chat_b.id, 0, "user", "Beta question")
                msg_b_ai = MessageRecord("b-a1", chat_b.id, 1, "assistant", "Beta answer")
                await backend.chats.save_messages(chat_b.id, [msg_b, msg_b_ai])

                app = SiopeApp(backend=backend)
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause(0.05)
                    pane = app.workspace.panes["pane_1"]
                    await app.load_chat_into_pane("pane_1", chat_a.id)
                    if pane.loading_task is not None:
                        await asyncio.wait_for(pane.loading_task, timeout=5.0)
                    await pilot.pause(0.05)
                    view = app.grid.pane_views["pane_1"]
                    self.assertTrue(view._turn_cache)
                    chat_a_keys = set(view._turn_cache.keys())

                    await app.load_chat_into_pane("pane_1", chat_b.id)
                    if pane.loading_task is not None:
                        await asyncio.wait_for(pane.loading_task, timeout=5.0)
                    await pilot.pause(0.05)
                    self.assertTrue(view._turn_cache)
                    self.assertTrue(chat_a_keys.isdisjoint(view._turn_cache.keys()))
                    for u_rec, ai_recs, _ in view._turn_cache.values():
                        if u_rec is not None:
                            self.assertEqual(u_rec.chat_id, chat_b.id)
                        for rec in ai_recs:
                            self.assertEqual(rec.chat_id, chat_b.id)

                    await execute_command(app, "/chat-close")
                    await pilot.pause(0.05)
                    self.assertEqual(view._turn_cache, {})
                    self.assertEqual(view._last_turn_lines, {})

    async def test_stream_pacing_buffer_drains_and_flushes_cleanly(self) -> None:
        from tui.state import PaneState

        pane = PaneState(pane_id="pane_1", created_seq=1)
        burst = "Merhaba dunya bu uzun bir blok cevaptir ve parcalar halinde akmalidir."
        pane.pending_live_text = burst
        steps = 0
        while pane.drain_pending_stream():
            steps += 1
            self.assertLessEqual(len(pane.live_text), len(burst))
            if steps > 50:
                self.fail("Stream pacing buffer did not drain")
        self.assertGreater(steps, 1)
        self.assertEqual(pane.live_text, burst)
        self.assertEqual(pane.pending_live_text, "")

        pane.pending_live_thinking = "dusunce adimi"
        pane.pending_live_text = "yanit"
        pane.flush_pending_stream()
        self.assertEqual(pane.live_thinking, "dusunce adimi")
        self.assertEqual(pane.live_text, burst + "yanit")
        pane.clear_live_stream()
        self.assertEqual(pane.live_text, "")
        self.assertEqual(pane.live_thinking, "")
        self.assertEqual(pane.pending_live_text, "")
        self.assertEqual(pane.pending_live_thinking, "")

    async def test_cross_platform_clipboard_command_selection(self) -> None:
        with patch("tui.app.sys.platform", "darwin"):
            with patch(
                "tui.app.shutil.which",
                side_effect=lambda c: "/usr/bin/pbcopy" if c == "pbcopy" else None,
            ):
                self.assertEqual(SiopeApp._clipboard_command(), (["pbcopy"], "utf-8"))

        with patch("tui.app.sys.platform", "win32"):
            with patch(
                "tui.app.shutil.which",
                side_effect=lambda c: "C:\\pwsh.exe" if c == "pwsh" else None,
            ):
                resolved = SiopeApp._clipboard_command()
                self.assertIsNotNone(resolved)
                assert resolved is not None
                self.assertEqual(resolved[0][0], "C:\\pwsh.exe")
                self.assertEqual(resolved[1], "utf-8")

            with patch(
                "tui.app.shutil.which",
                side_effect=lambda c: "C:\\clip.exe" if c == "clip" else None,
            ):
                self.assertEqual(SiopeApp._clipboard_command(), (["clip"], "utf-16"))

    async def test_update_command_direct_upgrade_and_guards(self) -> None:
        from unittest.mock import AsyncMock

        from siopechat_backend import UpdateInfo

        from tui import __version__
        from tui.commands.handlers import execute_command

        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                app = SiopeApp(backend=backend)
                async with app.run_test(size=(100, 30)) as pilot:
                    info_winget = UpdateInfo(
                        package_name="siopechat",
                        current_version=__version__,
                        latest_version="9.9.9",
                        update_available=True,
                        install_method="winget",
                        upgrade_command="winget upgrade TahsinCr.SiopeChat",
                        release_url="https://pypi.org/project/siopechat/",
                    )
                    with patch.object(
                        backend.updater, "check_update", AsyncMock(return_value=info_winget)
                    ):
                        await execute_command(app, "/update")
                        if app._update_task is not None:
                            await app._update_task
                        await pilot.pause(0.05)
                        card = app.workspace.focused.ephemeral_card
                        self.assertIsNotNone(card)
                        assert card is not None
                        self.assertEqual(card.title, "SiopeChat Update")
                        self.assertIn("9.9.9", card.body)
                        self.assertIn("winget upgrade TahsinCr.SiopeChat", card.body)
                        self.assertNotIn("/update apply", card.body)
                        self.assertIn(
                            app.lang.t(
                                "update_manual_required",
                                method="winget",
                                command="winget upgrade TahsinCr.SiopeChat",
                            ),
                            str(app.status_bar._toast),
                        )

                    info_pip = UpdateInfo(
                        package_name="siopechat",
                        current_version=__version__,
                        latest_version="9.9.9",
                        update_available=True,
                        install_method="pip",
                        upgrade_command="python -m pip install -U siopechat",
                        release_url="https://pypi.org/project/siopechat/",
                    )
                    fake_proc = AsyncMock()
                    fake_proc.returncode = 0
                    fake_proc.communicate = AsyncMock(return_value=(b"", b""))
                    toasts: list[str] = []
                    orig_toast = app.notify_toast

                    def _capture_toast(msg: str, *, ttl: float = 4.5) -> None:
                        toasts.append(msg)
                        orig_toast(msg, ttl=ttl)

                    with (
                        patch.object(app, "notify_toast", side_effect=_capture_toast),
                        patch.object(
                            backend.updater, "check_update", AsyncMock(return_value=info_pip)
                        ),
                        patch.object(backend.updater, "can_self_upgrade", return_value=True),
                        patch(
                            "tui.commands.handlers.system.asyncio.create_subprocess_exec",
                            new=AsyncMock(return_value=fake_proc),
                        ),
                    ):
                        await execute_command(app, "/update")
                        if app._update_task is not None:
                            await app._update_task
                        await pilot.pause(0.05)
                    self.assertIn(
                        app.lang.t("update_in_progress", version="9.9.9", method="pip"),
                        toasts,
                    )
                    self.assertIn(app.lang.t("update_success", version="9.9.9"), toasts)
                    self.assertIsNone(app.available_update_version)

                    info_latest = UpdateInfo(
                        package_name="siopechat",
                        current_version=__version__,
                        latest_version=__version__,
                        update_available=False,
                        install_method="pip",
                    )
                    with patch.object(
                        backend.updater, "check_update", AsyncMock(return_value=info_latest)
                    ):
                        await execute_command(app, "/update")
                        if app._update_task is not None:
                            await app._update_task
                        await pilot.pause(0.05)
                    self.assertIn(
                        app.lang.t("update_up_to_date", version=__version__),
                        str(app.status_bar._toast),
                    )

    async def test_news_command_and_post_update_one_time_auto_show(self) -> None:
        from tui import __version__
        from tui.commands.handlers import execute_command

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Brand-new install: /news must NOT auto-open on first launch
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                app = SiopeApp(backend=backend)
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause(0.05)
                    self.assertIsNone(app.workspace.focused.ephemeral_card)
                    saved = backend.settings.get().extra
                    self.assertTrue(saved.get("language_initialized"))
                    self.assertEqual(saved.get("last_seen_version"), __version__)

                    # Explicit /news command opens English CHANGELOG.md in Markdown card
                    await execute_command(app, "/news")
                    await pilot.pause(0.05)
                    card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(card)
                    assert card is not None
                    self.assertEqual(card.kind, "help")
                    self.assertIn("# Changelog", card.body)

            # 2) Updated install: shows /news ONCE on startup, never on next launch
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                extra = dict(backend.settings.get().extra)
                extra["last_seen_version"] = "2.4.2"
                await backend.settings.update(extra=extra)

                app = SiopeApp(backend=backend)
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause(0.05)
                    card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(card)
                    assert card is not None
                    self.assertIn("# Changelog", card.body)
                    self.assertEqual(
                        backend.settings.get().extra.get("last_seen_version"), __version__
                    )

            # Next startup with same version stays clean
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                app = SiopeApp(backend=backend)
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause(0.05)
                    self.assertIsNone(app.workspace.focused.ephemeral_card)

    async def test_first_prompt_streaming_auto_scrolls_to_bottom_unless_scrolled_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                app = SiopeApp(backend=backend)
                async with app.run_test(size=(90, 24)) as pilot:
                    await pilot.pause(0.05)
                    pane = app.workspace.focused
                    pane.account_key = acc.key
                    pane.provider = "chatgpt"
                    pane.chat_id = "c-scroll"
                    pane.streaming = True
                    pane.messages.append(MessageRecord("u1", "c-scroll", 0, "user", "First prompt"))
                    # Large multi-line burst crossing viewport height
                    pane.live_text = "\n\n".join(f"Line {i}" for i in range(40))
                    app.sync_ui(pane_id=pane.pane_id)
                    view = app.grid.pane_views[pane.pane_id]
                    for _ in range(20):
                        await pilot.pause(0.025)
                        if (
                            view._scroller.max_scroll_y > 0
                            and view._scroller.scroll_y >= view._scroller.max_scroll_y - 1
                        ):
                            break

                    self.assertGreater(view._scroller.max_scroll_y, 0)
                    self.assertTrue(view._follow_bottom)
                    self.assertGreaterEqual(
                        view._scroller.scroll_y, view._scroller.max_scroll_y - 1
                    )

                    # Manual scroll up stops auto-follow
                    view.scroll_home(animate=False)
                    await pilot.pause(0.05)
                    self.assertFalse(view._follow_bottom)
                    pane.live_text += "\n" + "\n".join(f"More {i}" for i in range(10))
                    app.sync_ui(pane_id=pane.pane_id)
                    await pilot.pause(0.05)
                    self.assertLess(view._scroller.scroll_y, 5)

    async def test_pane_state_transitions_and_rebound_chat_event(self) -> None:
        from types import SimpleNamespace

        from siopechat_backend import EventNames

        from tui.state import EphemeralCard, PaneState

        pane = PaneState(pane_id="p1", created_seq=1, account_key="chatgpt:a", provider="chatgpt")
        pane.chat_id = "chatgpt:a::local_123"
        pane.chat_title = "Draft"
        pane.project_id = "chatgpt:a::g-p-1"
        pane.project_name = "Work"
        pane.messages.append(MessageRecord("u1", "chatgpt:a::local_123", 0, "user", "hi"))
        pane.selected_turn_index = 0
        pane.ephemeral_card = EphemeralCard(title="Info", body="Body")
        pane.begin_edit(0, "ai_1")
        self.assertEqual(pane.editing_turn_index, 0)
        self.assertEqual(pane.editing_ai_msg_id, "ai_1")
        self.assertTrue(pane.cancel_edit())
        self.assertFalse(pane.cancel_edit())

        dummy_task = asyncio.create_task(asyncio.sleep(10))
        pane.pending_create_task = dummy_task
        pane.begin_edit(0)
        pane.reset_conversation(temporary=True, chat_title="Fresh Temp")
        await asyncio.sleep(0)
        self.assertTrue(dummy_task.cancelled())
        self.assertIsNone(pane.chat_id)
        self.assertEqual(pane.chat_title, "Fresh Temp")
        self.assertTrue(pane.temporary)
        self.assertIsNone(pane.project_id)
        self.assertIsNone(pane.project_name)
        self.assertEqual(pane.messages, [])
        self.assertIsNone(pane.selected_turn_index)
        self.assertIsNone(pane.editing_turn_index)
        self.assertIsNone(pane.editing_ai_msg_id)
        self.assertIsNone(pane.ephemeral_card)

        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                proj = await backend.projects.create(acc.key, "ProjRebind")
                chat = await backend.chats.create(acc.key, title="Renamed Chat", project_id=proj.id)
                app = SiopeApp(backend=backend)
                async with app.run_test(size=(90, 24)) as pilot:
                    await pilot.pause(0.05)
                    p = app.workspace.focused
                    p.account_key = acc.key
                    p.chat_id = f"{acc.key}::local_old"
                    ev = SimpleNamespace(
                        event_type=EventNames.CHAT_UPDATED,
                        account_key=acc.key,
                        chat_id=chat.id,
                        data={"rebound_from": f"{acc.key}::local_old", "remote_id": chat.remote_id},
                    )
                    await app.session.handle_backend_event(ev)
                    self.assertEqual(p.chat_id, chat.id)
                    self.assertEqual(p.chat_title, "Renamed Chat")
                    self.assertEqual(p.project_id, proj.id)

    async def test_windowed_ordinal_cold_project_cache_and_account_switch_reset(self) -> None:
        from tui.widgets.picker import PickerOption

        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                acc1 = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture-1"}
                )
                acc2 = await backend.accounts.add_from_cookies(
                    WebAIProviderType.GEMINI, {"session": "fixture-2"}
                )
                proj = await backend.projects.create(acc1.key, "ColdProj")
                chat = await backend.chats.create(acc1.key, title="WinChat", project_id=proj.id)
                app = SiopeApp(backend=backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(100, 26)) as pilot:
                        await pilot.pause(0.05)
                        p = app.workspace.focused
                        p.account_key = acc1.key
                        p.provider = acc1.provider
                        p.chat_id = chat.id
                        p.project_id = proj.id
                        p.project_name = proj.name
                        p.has_older = True
                        p.oldest_ordinal = 10
                        p.messages = [MessageRecord("m10", chat.id, 10, "user", "Older edge")]

                        # 1) Windowed ordinal must advance from last ordinal, not len(messages)
                        with patch.object(app, "start_turn_stream", lambda _pane, _fn: None):
                            await app._send_prompt(p, "Next windowed msg")
                        self.assertEqual(p.messages[-1].ordinal, 11)

                        # 2) Cold project cache must not crash handle_backend_event
                        app.completion_cache._projects.clear()
                        ev = SimpleNamespace(
                            event_type=EventNames.CHAT_UPDATED,
                            account_key=acc1.key,
                            chat_id=chat.id,
                            data={"title_changed": True},
                        )
                        await app.session.handle_backend_event(ev)
                        self.assertEqual(p.project_id, proj.id)

                        # 3) Switching to another account resets chat/project/messages
                        await app.pickers.apply_account_option(
                            PickerOption(id=acc2.key, label=acc2.key, payload=acc2)
                        )
                        self.assertEqual(p.account_key, acc2.key)
                        self.assertIsNone(p.chat_id)
                        self.assertIsNone(p.project_id)
                        self.assertEqual(p.messages, [])

    async def test_scrollbar_appears_when_chat_grows_past_viewport(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                chat = await backend.chats.create(acc.key, title="GrowScroll")
                short_msgs = [
                    MessageRecord("u0", chat.id, 0, "user", "Hi"),
                    MessageRecord("a0", chat.id, 1, "assistant", "Hello"),
                ]
                await backend.chats.save_messages(chat.id, short_msgs)
                app = SiopeApp(backend=backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(100, 30)) as pilot:
                        await pilot.pause(0.05)
                        await app.load_chat_into_pane(app.workspace.focused_id, chat.id)
                        if app.workspace.focused.loading_task is not None:
                            await asyncio.wait_for(app.workspace.focused.loading_task, timeout=5.0)
                        await pilot.pause(0.05)
                        view = app.grid.pane_views[app.workspace.focused_id]
                        sc = view._scroller
                        self.assertFalse(sc.show_vertical_scrollbar)

                        long_msgs = list(short_msgs)
                        for t in range(1, 7):
                            long_msgs.append(
                                MessageRecord(f"u{t}", chat.id, t * 2, "user", f"Question {t}?")
                            )
                            long_msgs.append(
                                MessageRecord(
                                    f"a{t}",
                                    chat.id,
                                    t * 2 + 1,
                                    "assistant",
                                    "\n\n".join(f"Line {j}" for j in range(12)),
                                )
                            )
                        app.workspace.focused.messages = long_msgs
                        app.sync_ui()
                        await pilot.pause(0.15)
                        self.assertTrue(sc.show_vertical_scrollbar)
                        self.assertGreater(sc.max_scroll_y, 0)
                        self.assertEqual(sc.scroll_y, sc.max_scroll_y)
                        await pilot.press("pageup")
                        await pilot.pause(0.05)
                        self.assertLess(sc.scroll_y, sc.max_scroll_y)

    async def test_deferred_turns_wrap_show_prompts_and_finish_all_batches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                chat = await backend.chats.create(acc.key, title="Deferred")
                long_line = "word " * 40
                msgs: list[MessageRecord] = []
                for t in range(10):
                    msgs.append(MessageRecord(f"u{t}", chat.id, t * 2, "user", f"Prompt {t}"))
                    msgs.append(
                        MessageRecord(f"a{t}", chat.id, t * 2 + 1, "assistant", long_line.strip())
                    )
                await backend.chats.save_messages(chat.id, msgs)

                app = SiopeApp(backend=backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(80, 24)) as pilot:
                        await pilot.pause(0.05)
                        pane = app.workspace.focused
                        pane.messages = msgs
                        pane.chat_id = chat.id
                        view = app.grid.pane_views[pane.pane_id]
                        view._defer_uncached_turns = True
                        app.sync_ui()
                        await pilot.pause(0.05)

                        plain_lines = [ln.plain for ln in view._body._lines]
                        self.assertTrue(any("▎ › Prompt 0" in ln for ln in plain_lines))
                        body_w = view._body._content_width
                        self.assertTrue(all(ln.cell_len <= body_w for ln in view._body._lines))

                        # _finish_deferred_precompute must drain all batches even with max_turns=3
                        await app._finish_deferred_precompute(pane, max_turns=3)
                        self.assertFalse(view._defer_uncached_turns)

                        # clear_chat_caches must also reset _defer_uncached_turns
                        view._defer_uncached_turns = True
                        view.clear_chat_caches(chat_id=None)
                        self.assertFalse(view._defer_uncached_turns)

    async def test_loading_another_pane_does_not_cancel_deferred_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                account = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "fixture"}
                )
                first_chat = await backend.chats.create(account.key, title="First")
                second_chat = await backend.chats.create(account.key, title="Second")
                app = SiopeApp(backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(120, 32)) as pilot:
                        await pilot.pause()
                        first = app.workspace.focused
                        await app.split_focused("h")
                        second = app.workspace.focused
                        self.assertIsNot(first, second)
                        started, release, finished = (asyncio.Event() for _ in range(3))
                        precompute = app._precompute_pane_turns_offthread

                        async def gated(pane, messages, **options):
                            if pane is first and options.get("max_turns") == 8:
                                started.set()
                                await release.wait()
                                has_more = await precompute(pane, messages, **options)
                                if not has_more:
                                    finished.set()
                                return has_more
                            return await precompute(pane, messages, **options)

                        with patch.object(
                            app, "_precompute_pane_turns_offthread", side_effect=gated
                        ):
                            for pane, chat in ((first, first_chat), (second, second_chat)):
                                pane.apply_summary(chat)
                                messages = tuple(
                                    MessageRecord(
                                        f"{chat.id}-{i}", chat.id, i, "user", f"Prompt {i}"
                                    )
                                    for i in range(4)
                                )
                                await app._apply_loaded_window(
                                    pane, chat.id, ChatWindow(chat, messages, False, 0, 0, True)
                                )
                                await asyncio.wait_for(started.wait(), timeout=2)
                            release.set()
                            await asyncio.wait_for(finished.wait(), timeout=2)
                            self.assertFalse(
                                app.grid.pane_views[first.pane_id]._defer_uncached_turns
                            )

    def test_mascot_frame_cache_reuses_rendered_lines(self) -> None:
        from tui.mascot import MascotRenderer, _render_mascot_frame
        from tui.theme import load_theme, rich_style

        theme, _ = load_theme("amethyst")
        self.assertIs(rich_style(theme.accent, bold=True), rich_style(theme.accent, bold=True))

        _render_mascot_frame.cache_clear()
        mascot = MascotRenderer()
        first = mascot.render_rich(0, theme.mascot, size="hero")
        hits_after_first = _render_mascot_frame.cache_info().hits
        second = mascot.render_rich(mascot.frame_count, theme.mascot, size="hero")
        hits_after_second = _render_mascot_frame.cache_info().hits

        self.assertGreater(hits_after_second, hits_after_first)
        self.assertEqual([ln.plain for ln in first], [ln.plain for ln in second])

    def test_status_and_stream_bars_align_cjk_and_skip_redundant_updates(self) -> None:
        from rich.cells import cell_len

        from tui.lang import load_language
        from tui.mascot import MascotRenderer
        from tui.state import PaneState
        from tui.theme import load_theme
        from tui.widgets.status_bar import StatusBarWidget, StreamingBarWidget

        theme, _ = load_theme("amethyst")
        lang = load_language("zh-tw")
        mascot = MascotRenderer()
        pane = PaneState(
            pane_id="pane_0", created_seq=0, account_key="chatgpt:work", provider="chatgpt"
        )
        pane.streaming = True
        pane.live_text = "Streaming"
        pane.live_tok_s = 12.0
        pane.live_spark = [1.0, 2.0]

        stream_bar = StreamingBarWidget(theme=theme, lang=lang, mascot=mascot)
        with patch.object(stream_bar, "update") as spy_stream:
            stream_bar.sync_stream(pane, frame_idx=0, spinner="⠋", width=50)
            self.assertEqual(spy_stream.call_count, 1)
            rendered = spy_stream.call_args.args[0]
            self.assertLessEqual(cell_len(rendered.plain), 50)
            stream_bar.sync_stream(pane, frame_idx=1, spinner="⠋", width=50)
            self.assertEqual(spy_stream.call_count, 1)

        status_bar = StatusBarWidget(theme=theme, lang=lang)
        pane.model = "gpt-5"
        with patch.object(status_bar, "update") as spy_status:
            status_bar.sync_status(pane, pane_count=1, focused_idx=0, width=60)
            self.assertEqual(spy_status.call_count, 1)
            status_bar.sync_status(pane, pane_count=1, focused_idx=0, width=60)
            self.assertEqual(spy_status.call_count, 1)
            status_bar.set_toast("Done")
            status_bar.sync_status(pane, pane_count=1, focused_idx=0, width=60)
            self.assertEqual(spy_status.call_count, 2)
            pane.model = "gpt-5-mini"
            status_bar.sync_status(pane, pane_count=1, focused_idx=0, width=60)
            self.assertEqual(spy_status.call_count, 3)

    def test_sidebar_refreshes_on_metadata_and_attachment_name_and_resolves_icon(self) -> None:
        from dataclasses import replace

        from siopechat_backend import MessageMetrics, SourceRecord

        from tui.lang import load_language
        from tui.state import PaneState
        from tui.theme import PROVIDERS, load_theme
        from tui.widgets.sidebar import RightSidebar

        theme, _ = load_theme("amethyst")
        lang = load_language("zh-tw")
        sidebar = RightSidebar(theme=theme, lang=lang)
        pane = PaneState(pane_id="pane_0", created_seq=0, account_key="claude:work", provider="")
        pane.pending_attachments = [Path("/tmp/first.py")]
        msg = MessageRecord("m1", "c1", 0, "assistant", "Ready")
        pane.messages = [msg]

        with patch.object(sidebar._content, "update") as spy_update:
            sidebar.sync_state(pane)
            self.assertEqual(spy_update.call_count, 1)
            rendered_first = spy_update.call_args.args[0].plain
            self.assertIn(f"{PROVIDERS['claude'][0]} claude:work", rendered_first)

            # Replacing pending attachment (same count, different name) must refresh sidebar
            pane.pending_attachments = [Path("/tmp/second.py")]
            sidebar.sync_state(pane)
            self.assertEqual(spy_update.call_count, 2)
            self.assertIn("second.py", spy_update.call_args.args[0].plain)

            # Finalizing metrics / sources on same-length last message must refresh sidebar
            pane.messages = [
                replace(
                    msg,
                    metrics=MessageMetrics(
                        tokens_per_second=42.0, token_count=100, duration_seconds=2.4
                    ),
                    sources=(SourceRecord(id="s1", title="Docs", url="https://example.com"),),
                )
            ]
            sidebar.sync_state(pane)
            self.assertEqual(spy_update.call_count, 3)
            rendered_final = spy_update.call_args.args[0].plain
            self.assertIn("42.0 tok/s", rendered_final)
            self.assertIn("Docs", rendered_final)

    async def test_strip_cache_fifo_eviction_and_composer_height_short_circuit(self) -> None:
        from tui.widgets.chat_pane import ChatBodyView

        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                app = SiopeApp(backend)
                with patch.object(app, "_startup_catalogs_and_sync", new_callable=AsyncMock):
                    async with app.run_test(size=(100, 30)) as pilot:
                        await pilot.pause()
                        body = ChatBodyView()
                        await app.mount(body)
                        from rich.text import Text

                        body.set_lines([Text(f"line {i}") for i in range(600)], width=40)
                        for y in range(520):
                            body.render_line(y)
                        self.assertEqual(len(body._strip_cache), 512)
                        self.assertNotIn((0, 40), body._strip_cache)
                        self.assertIn((519, 40), body._strip_cache)

                        app.composer.load_text("a\nb")
                        self.assertEqual(app.composer._visual_line_count(max_lines=4), 2)
                        app.composer.load_text("\n".join(f"line {i}" for i in range(200)))
                        with patch(
                            "tui.widgets.composer.cell_len", side_effect=lambda s: len(s)
                        ) as spy_cell:
                            self.assertEqual(app.composer._visual_line_count(max_lines=4), 4)
                            self.assertEqual(spy_cell.call_count, 4)

    def test_sparkline_proportional_scaling_and_full_history_resampling(self) -> None:
        from tui.theme import sparkline

        self.assertEqual(sparkline([]), "")
        self.assertEqual(sparkline([0.0, 0.0]), "")

        # Steady stream stays near the top instead of jittering to '▁' via min-max scaling
        steady = sparkline([48.0, 50.0, 49.0, 51.0], width=8)
        self.assertEqual(steady, "████")

        # True ramp-up rises monotonically
        ramp = sparkline([10.0, 25.0, 50.0, 80.0], width=8)
        self.assertLess(ramp[0], ramp[-1])

        # Long history (> width) resamples across the full turn rather than keeping only tail
        full_samples = [10.0] * 12 + [80.0] * 12
        chart = sparkline(full_samples, width=8)
        self.assertEqual(len(chart), 8)
        self.assertEqual(chart[:4], "▂▂▂▂")
        self.assertEqual(chart[4:], "████")


if __name__ == "__main__":
    unittest.main()
