"""Smoke integration tests against the real `siopechat-daemon --mock` binary."""

from __future__ import annotations

import asyncio
import os
import signal
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from siopechat_backend import SiopeBackend

from tui.app import SiopeApp
from tui.commands.handlers import apply_turn_action


class RealDaemonIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_edit_and_retry_keep_pane_and_daemon_history_in_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid = None
            try:
                async with SiopeBackend.open(root=tmp, mock=True) as backend:
                    pid = int((await backend.status())["pid"])
                    await backend.settings.update(auto_sync_chats=False)
                    account = await backend.accounts.import_cookies(
                        "chatgpt", [{"name": "session", "value": "tok"}], label="main"
                    )
                    chat = await backend.chats.create(account.key, title="Turns")
                    app = SiopeApp(backend=backend)
                    async with app.run_test(size=(100, 30)) as pilot:
                        await pilot.pause()
                        pane = app.workspace.focused
                        pane.apply_summary(chat)

                        async def check_history(prompt: str) -> None:
                            for _ in range(500):
                                if not app.streams.is_pane_streaming(pane):
                                    break
                                await asyncio.sleep(0.01)
                            self.assertFalse(app.streams.is_pane_streaming(pane))
                            saved = (await backend.chats.open(chat.id)).messages
                            self.assertEqual([m.ordinal for m in saved], [0, 1])
                            self.assertEqual(saved[0].text, prompt)
                            self.assertEqual([m.id for m in pane.messages], [m.id for m in saved])

                        await app._send_prompt(pane, "first")
                        await check_history("first")
                        # Simulate a lost completion ID on an older client.
                        pane.messages[0] = replace(pane.messages[0], id="pending_u_missing")
                        pane.selected_turn_index = 0
                        await apply_turn_action(app, "edit", "second")
                        await check_history("second")
                        pane.selected_turn_index = 0
                        await apply_turn_action(app, "edit")
                        await app.stream.submit_composer("third")
                        await check_history("third")
                        pane.selected_turn_index = 0
                        await apply_turn_action(app, "retry")
                        await check_history("third")
                        pane.messages[-1] = replace(pane.messages[-1], id="missing")
                        original = list(pane.messages)
                        pane.selected_turn_index = 0
                        await apply_turn_action(app, "retry")
                        for _ in range(500):
                            if not app.streams.is_pane_streaming(pane):
                                break
                            await asyncio.sleep(0.01)
                        self.assertFalse(app.streams.is_pane_streaming(pane))
                        self.assertEqual(pane.messages, original)
            finally:
                if pid:
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass

    async def test_real_mock_daemon_events_capabilities_temp_and_attachments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_events: list[str] = []
            daemon_pid: int | None = None
            try:
                async with SiopeBackend.open(
                    root=tmp,
                    mock=True,
                    client_name="siopechat-test",
                    client_version="2.5.3",
                    on_state_change=state_events.append,
                ) as backend:
                    status = await backend.status()
                    daemon_pid = int(status.get("pid") or 0) or None
                    await backend.subscribe_events()

                    # Cold account capabilities must be populated immediately after import.
                    acc = await backend.accounts.import_cookies(
                        "chatgpt", [{"name": "session", "value": "tok"}], label="main"
                    )
                    self.assertTrue(acc.capabilities)
                    listed = await backend.accounts.list()
                    self.assertEqual(len(listed), 1)
                    self.assertTrue(listed[0].capabilities)

                    # BroadcastEvent must populate top-level account_key.
                    ev = await asyncio.wait_for(backend.next_event(), timeout=3.0)
                    self.assertEqual(ev.event_type, "account.added")
                    self.assertEqual(ev.account_key, acc.key)

                    # Persistent chat with attachment persists user attachment metadata.
                    doc = Path(tmp) / "note.md"
                    doc.write_text("# Hello", encoding="utf-8")
                    chat = await backend.chats.create(acc.key, title="Real Smoke")
                    chunks = [
                        u
                        async for u in backend.messages.send(
                            chat.id, "summarize", attachments=[str(doc)]
                        )
                    ]
                    self.assertTrue(any(u.kind == "completed" for u in chunks))
                    atts = await backend.downloads.list_chat_attachments(chat.id)
                    self.assertEqual(len(atts), 1)
                    self.assertEqual(atts[0].name, "note.md")
                    self.assertEqual(atts[0].mime_type, "text/markdown")

                    # Temporary chat emits exactly one generation_end before completed.
                    tmp_chat = await backend.chats.create(acc.key, temporary=True)
                    tmp_events = [
                        u.kind async for u in backend.messages.send(tmp_chat.id, "hi temp")
                    ]
                    self.assertEqual(tmp_events.count("generation_end"), 1)
                    self.assertEqual(tmp_events[-1], "completed")

                    # Schedule CRUD works cleanly with UTC cron.
                    sched = await backend.schedules.create(
                        name="Daily",
                        kind="cron",
                        expr="0 12 * * *",
                        timezone="UTC",
                        account_key=acc.key,
                        prompt="ping",
                    )
                    self.assertEqual(sched.timezone, "UTC")
                    self.assertTrue(await backend.schedules.delete(sched.id))

                    # Updater reports install_method and honors package_name.
                    upd = await backend.updater.check_update(
                        package_name="siopechat", current_version="2.5.3"
                    )
                    self.assertEqual(upd.package_name, "siopechat")
                    self.assertEqual(upd.current_version, "2.5.3")
                    self.assertFalse(upd.update_available)
            finally:
                if daemon_pid:
                    try:
                        os.kill(daemon_pid, signal.SIGTERM)
                    except OSError:
                        pass
