"""Role gutters, focus recovery, scroll bursts and project membership regressions."""

import asyncio
import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from webaiprovider import (
    Capability,
    ChatGPTError,
    ChatGPTWebAIProvider,
    MemoryCredentialStore,
    WebAIAccount,
)
from webaiprovider.providers.chatgpt.auth import BrowserSession
from webaiprovider.providers.chatgpt.client import ChatGPTClient
from webaiprovider.transport.base import Transport

from bootstrap import create_application
from tests import tui_support as interaction
from tests.async_support import run_sync
from tests.tui_support import ResizableOutput, click, immediate, terminal
from tui.styles import ICONS
from tui.widgets import TranscriptControl, TranscriptGutter


class PolishTests(unittest.TestCase):
    def test_toolbar_skips_message_ranges_from_a_superseded_transcript(self):
        view = SimpleNamespace(
            transcript_rows=lambda viewport_height: (([("class:transcript", "Message")], 0),),
            transcript_cursor_position=lambda: Point(0, 0),
            message_ranges=[(0, 3, 4)],
            messages=[{"role": "assistant", "text": "Current message"}],
            message_selection=False,
            selected_message=None,
        )

        content = TranscriptControl(view).create_content(40, 1)

        self.assertEqual(content.line_count, 1)
        self.assertEqual(content.get_line(0), [("class:transcript", "Message")])

    def test_toolbar_follows_rows_requested_after_scroll_changes(self):
        view = SimpleNamespace(
            transcript_rows=lambda viewport_height: tuple(
                ([("class:transcript", f"Line {i}")], 0) for i in range(100)
            ),
            transcript_cursor_position=lambda: Point(0, 0),
            transcript_window=SimpleNamespace(vertical_scroll=50),
            message_ranges=[(10, 15, 0), (48, 55, 1), (80, 90, 2)],
            messages=[
                {"role": "assistant", "text": "Message 0"},
                {"role": "assistant", "text": "Message 1"},
                {"role": "assistant", "text": "Message 2"},
            ],
            message_selection=False,
            selected_message=None,
        )
        control = TranscriptControl(view)
        control._message_toolbar = Mock(side_effect=lambda index, _width: [("toolbar", str(index))])
        content = control.create_content(40, 10)
        view.transcript_window.vertical_scroll = 80
        self.assertEqual(content.get_line(88), [("toolbar", "2")])
        self.assertEqual(control._toolbar_rows, {88: 2})
        view.transcript_window.vertical_scroll = 10
        self.assertEqual(content.get_line(13), [("toolbar", "0")])

    def test_gutter_prefix_uses_rendered_roles_and_ignores_stale_ranges(self):
        view = SimpleNamespace(
            messages=[], message_ranges=[(0, 1, 0), (1, 2, 3)], _transcript_roles=("assistant",)
        )
        gutter = TranscriptGutter(view)
        gutter.refresh()
        assistant_marker = ICONS["role.assistant"].icon
        self.assertIn(assistant_marker, gutter(0, 0)[0][1])
        self.assertNotIn(assistant_marker, gutter(1, 0)[0][1])
        self.assertNotIn(assistant_marker, gutter(0, 1)[0][1])
        del view._transcript_roles
        gutter.refresh()
        self.assertNotIn(assistant_marker, gutter(0, 0)[0][1])

    def test_palette_and_keyboard_share_canonical_actions(self):
        from settings import DEFAULT_KEYBINDINGS

        with terminal() as (v, _):
            self.assertEqual(set(DEFAULT_KEYBINDINGS), set(v.action_handlers))
            self.assertIn("edit.copy", v.action_handlers)
            self.assertIn("edit.paste", v.action_handlers)
            v.open_palette()
            ids = [item["id"] for item in v.palette_items]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual(ids[0], "chat.new")
            v.dispatch_action("chat.new")
            self.assertEqual(len(v.tabs), 2)

    def test_multiple_tabs_are_capped_and_controls_stay_at_right(self):
        from prompt_toolkit.utils import get_cwidth

        with terminal() as (v, _):
            v.new_tab()
            fragments = v.render_tabs()
            self.assertEqual(sum(get_cwidth(f[1]) for f in fragments), v.terminal_width())
            self.assertTrue(
                all(get_cwidth(f[1]) <= 22 for f in fragments if f[0] == "class:tab.active")
            )
            self.assertEqual("".join(f[1] for f in fragments[-4:]), " ‹  ›  +  ⊗ ")

    def test_project_move_detach_failure_and_draft_preserve_context(self):
        move = Mock()
        with terminal(move_conversation=move) as (v, _):
            v._read_in_background = immediate
            v.project_items = {"g-p-work": {"id": "g-p-work", "name": "Work"}}
            v.messages = [{"role": "user", "text": "Keep history"}]
            v.conversation_id = "chat"
            v.input.text = "Keep draft"
            v.sidebar_items = [{"id": "chat", "title": "Chat"}]
            v.handle_command("/project g-p-work")
            move.assert_called_once_with("chat", "g-p-work")
            self.assertEqual(v.sidebar_items[0]["project_id"], "g-p-work")
            self.assertEqual(v.messages[0]["text"], "Keep history")
            self.assertEqual(v.input.text, "Keep draft")
            self.assertEqual(len(v.tabs), 1)
            move.side_effect = RuntimeError("denied")
            v.choose_project("")
            self.assertEqual(v.current_project["id"], "g-p-work")
            self.assertIn("denied", v.status)
            self.assertEqual(v.background_jobs, 0)
            move.side_effect = None
            v.choose_project("")
            self.assertEqual(v.current_project, {})
            self.assertIsNone(v.sidebar_items[0]["project_id"])
            move.assert_called_with("chat", None)
            v.new_tab()
            move.reset_mock()
            v.choose_project("g-p-work")
            move.assert_not_called()
            self.assertEqual(v.current_project["id"], "g-p-work")

    def test_project_header_picker_and_account_label(self):
        with terminal() as (v, _):
            v.projects_loaded = True
            v.current_project = {"id": "g-p-work", "name": "Work"}
            project = next(f for f in v.render_chat_header() if f[0] == "class:metadata.project")
            self.assertIn("Work", project[1])
            click(project)
            self.assertIn("project.select:", [i["id"] for i in v.palette_items])
            self.assertNotIn("command.temporary", [i["id"] for i in v.palette_items])
            self.assertIn("Hesaplar", "".join(f[1] for f in v.render_footer()))
            style = v.app.style
            self.assertEqual(
                style.get_attrs_for_style_str("class:metadata.project").color, "679bd4"
            )
            self.assertEqual(
                style.get_attrs_for_style_str("class:tab.active").bgcolor,
                style.get_attrs_for_style_str("class:tab").bgcolor,
            )

    def test_temporary_chat_control_sits_after_project_and_respects_provider_capability(self):
        with terminal() as (v, _):
            v.provider_features = frozenset({Capability.PROJECTS, Capability.TEMPORARY})
            fragments = v.render_chat_header()
            project_index = next(
                i for i, f in enumerate(fragments) if f[0] == "class:metadata.project"
            )
            temporary_index = next(
                i for i, f in enumerate(fragments) if f[0].startswith("class:metadata.temporary")
            )
            self.assertGreater(temporary_index, project_index)
            self.assertIn("Geçici", fragments[temporary_index][1])
            self.assertEqual(fragments[temporary_index][0], "class:metadata.temporary.disabled")
            self.assertIn(ICONS["disabled"].icon, fragments[temporary_index][1])
            self.assertNotIn("Kapalı", fragments[temporary_index][1])
            count = len(v.tabs)
            v.input.text = "Draft stays here"
            v.current_project = {"id": "project", "name": "Work"}
            click(fragments[temporary_index])
            self.assertTrue(v.temporary)
            self.assertEqual(len(v.tabs), count)
            self.assertEqual(v.input.text, "Draft stays here")
            self.assertEqual(v.current_project, {})
            header_fragments = v.render_chat_header()
            header = "".join(fragment[1] for fragment in header_fragments)
            self.assertIn("Geçici", header)
            self.assertIn(ICONS["running"].icon, header)
            self.assertNotIn("Açık", header)
            v.toggle_temporary_chat()
            self.assertFalse(v.temporary)

            v.conversation_id = "saved-chat"
            v.toggle_temporary_chat()
            self.assertFalse(v.temporary)
            self.assertIn("ilk mesajdan önce", v.status)

            v.provider_features = frozenset({Capability.PROJECTS})
            header_fragments = v.render_chat_header()
            header = "".join(fragment[1] for fragment in header_fragments)
            self.assertIn("Geçici", header)
            unsupported_control = next(
                fragment
                for fragment in header_fragments
                if fragment[0] == "class:metadata.temporary.disabled"
            )
            self.assertNotIn("Desteklenmiyor", header)
            self.assertNotIn(ICONS["disabled"].icon, unsupported_control[1])
            v.toggle_temporary_chat()
            self.assertFalse(v.temporary)
            self.assertIn("desteklemiyor", v.status)

    def test_role_markers_first_line_only_and_reasoning_before_answer(self):
        with terminal(
            initial_messages=[
                {"role": "user", "text": "Question"},
                {"role": "assistant", "text": "Answer"},
                {"role": "reasoning", "text": "Summary"},
            ]
        ) as (v, _):
            rendered = v.render_transcript()
            self.assertLess(rendered.index("Summary"), rendered.index("Answer"))
            starts = {v.messages[i]["role"]: line for line, _, i in v.message_ranges}
            gutter = TranscriptGutter(v)
            gutter.refresh()
            rows = [
                gutter(starts["user"], 0),
                gutter(starts["user"] + 1, 0),
                gutter(starts["reasoning"], 0),
                gutter(starts["assistant"], 0),
                gutter(starts["assistant"], 1),
            ]
            self.assertEqual(
                [r[0][1].strip() for r in rows],
                [
                    ICONS["role.user"].icon,
                    "",
                    ICONS["role.reasoning"].icon,
                    ICONS["role.assistant"].icon,
                    "",
                ],
            )
            self.assertIn(
                "48;2;41;46;55", v.renderer.render("reasoning", "Summary", 60, True, False)
            )

    def test_wheel_burst_accumulates_without_waiting_for_render(self):
        with terminal() as (v, _):
            w = v.transcript_window
            w.render_info = SimpleNamespace(
                vertical_scroll=40, content_height=200, window_height=20
            )
            w.vertical_scroll = 40
            for _ in range(4):
                w._scroll_up()
            self.assertEqual(w.vertical_scroll, 24)
            for _ in range(6):
                w._scroll_down()
            self.assertEqual(w.vertical_scroll, 48)
            self.assertFalse(v.follow_output)

    def test_provider_requires_server_membership_confirmation(self):
        requests = []
        membership = ["g-p-work"]

        class MembershipTransport(Transport):
            def __init__(self):
                super().__init__("https://chatgpt.com")

            def send(self, method, path, **options):
                requests.append((method, path, options))
                if method == "PATCH":
                    payload = {"id": "chat", "gizmo_id": membership[0]}
                else:
                    payload = {"id": "chat", "gizmo_id": membership[0], "messages": []}
                return SimpleNamespace(
                    status_code=200,
                    headers={"content-type": "application/json"},
                    content=json.dumps(payload).encode(),
                    text=json.dumps(payload),
                    json=lambda: payload,
                )

            def stream(self, method, path, **options):
                return nullcontext()

            def close(self):
                pass

        store = MemoryCredentialStore(
            {
                "version": 1,
                "url": "https://chatgpt.com/backend-api/conversations",
                "headers": {"authorization": "Bearer token"},
            }
        )
        client = ChatGPTClient(
            BrowserSession(store), authenticate=False, transport=MembershipTransport()
        )
        try:
            client.move_conversation("chat", "g-p-work")
            self.assertEqual(requests[0][0], "PATCH")
            self.assertEqual(requests[0][2]["json"], {"gizmo_id": "g-p-work"})
            with self.assertRaises(ChatGPTError):
                client.move_conversation("chat", None)
            membership[0] = None
            client.move_conversation("chat", None)
            self.assertEqual(requests[-1][2]["json"], {"gizmo_id": None})
            with self.assertRaises(ValueError):
                client.move_conversation("chat", "g-custom")
        finally:
            client.close()

    def test_common_provider_exposes_membership_operation(self):
        client = Mock()
        client.get_conversation.return_value = {
            "id": "chat",
            "conversation_id": "chat",
            "title": "Chat",
            "messages": [],
        }
        factory = Mock(return_value=client)
        account = WebAIAccount("default", "chatgpt", MemoryCredentialStore({}))
        provider = ChatGPTWebAIProvider(account, client_factory=factory)
        provider._opened = True
        self.assertIn(Capability.PROJECT_MEMBERSHIP, provider.capabilities)
        chat = provider.chats.get("chat", metadata_only=True)
        chat.move_to("g-p-work")
        client.move_conversation.assert_called_once_with("chat", "g-p-work")
        provider.close()

    def test_move_conversation_preserves_active_conversation_pointer(self):
        with tempfile.TemporaryDirectory() as folder:
            api = create_application(Path(folder))
            try:
                accounts = api.get("accounts")
                key = accounts.add("chatgpt", "ChatGPT")
                accounts.set_active(key, "other")
                chat = Mock()
                chat._move_to = AsyncMock(return_value=SimpleNamespace(id="chat"))
                chat.move_to = AsyncMock(return_value=SimpleNamespace(id="chat"))
                prov = Mock(
                    opened=True, capabilities={Capability.PROJECT_MEMBERSHIP}, close=AsyncMock()
                )
                accounts._providers[key] = prov
                accounts._chats[key, "chat"] = chat
                chat.provider = prov
                run_sync(
                    accounts.callbacks(key)["move_conversation"](f"@{key}/chat", f"@{key}/g-p-work")
                )
                chat.move_to.assert_called_once_with("g-p-work")
                self.assertEqual(accounts.active_conversation(key), "other")
            finally:
                run_sync(api.runtime.aclose)


class FocusTests(unittest.IsolatedAsyncioTestCase):
    settle = staticmethod(interaction.wait_until)

    async def test_modified_enter_inserts_newline_without_sending(self):
        for sequence in (b"\x1b[13;2u", b"\x1b[27;2;13~", b"\x1b[13;2~", b"\n"):
            with terminal() as (v, pipe):
                run = asyncio.create_task(v.app.run_async())
                try:
                    await self.settle(lambda: v.app.is_running)
                    pipe.send_text("first")
                    pipe.send_bytes(sequence)
                    pipe.send_text("second")
                    await self.settle(lambda: v.input.text == "first\nsecond")
                    self.assertFalse(v.busy)
                finally:
                    v.app.exit()
                    await run

    async def test_mouse_returns_focus_to_composer_then_ctrl_d_works_on_message(self):
        with terminal(initial_messages=[{"role": "assistant", "text": "Answer"}]) as (v, pipe):
            run = asyncio.create_task(v.app.run_async())
            try:
                await self.settle(lambda: v.transcript_window.render_info is not None)
                v.select_message(0)
                # Same handler Prompt Toolkit invokes for a click in the composer.
                with set_app(v.app):
                    v.input.control.mouse_handler(
                        MouseEvent(
                            Point(0, 0), MouseEventType.MOUSE_UP, MouseButton.LEFT, frozenset()
                        )
                    )
                self.assertIs(v.app.layout.current_control, v.input.control)
                pipe.send_text("draft")
                await self.settle(lambda: v.input.text == "draft")
                v.input.text = ""
                v.select_message(0)
                pipe.send_bytes(b"\x04")
                await asyncio.wait_for(run, 1)
            finally:
                if v.app.is_running:
                    v.app.exit()
                await run

    async def test_wheel_position_and_first_line_marker_survive_redraw(self):
        with terminal(
            output=ResizableOutput(rows=24, columns=90),
            initial_messages=[
                {"role": "user" if i % 2 == 0 else "assistant", "text": f"Message {i}"}
                for i in range(80)
            ],
        ) as (v, _):
            run = asyncio.create_task(v.app.run_async())
            try:
                await self.settle(
                    lambda: (
                        v.transcript_window.render_info is not None and v.transcript_line_count > 80
                    )
                )
                w = v.transcript_window
                bottom = w.vertical_scroll
                for _ in range(5):
                    w._scroll_up()
                v.app.invalidate()
                await self.settle(lambda: w.render_info.vertical_scroll == bottom - 20)
                before = w.vertical_scroll
                v.status = "Changed"
                v.app.invalidate()
                await asyncio.sleep(0.06)
                self.assertEqual(w.vertical_scroll, before)
                info = w.render_info
                gutter = TranscriptGutter(v)
                gutter.refresh()
                rows = [
                    gutter(info.visible_line_to_row_col[row][0], 0)
                    for row in range(info.window_height)
                    if row in info.visible_line_to_row_col
                ]
                self.assertTrue(
                    any(
                        ICONS["role.assistant"].icon in fragment[1]
                        for row in rows
                        for fragment in row
                    )
                )
            finally:
                v.app.exit()
                await run
