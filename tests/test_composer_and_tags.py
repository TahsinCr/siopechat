"""Tests for live composer highlighting, @ atomic tag chains, Tab & Esc priority stack."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from siopechat_backend import SiopeBackend, WebAIProviderType

from tests.fakes import FakeProviderRegistry
from tui.app import SiopeApp
from tui.commands.completer import CompletionCache, build_at_picker, build_slash_picker
from tui.commands.completer.core import path_completions
from tui.commands.tags import TagSegment, active_at_query, expand_tags_for_send, find_urls
from tui.controllers.picker import PickerController
from tui.widgets.picker import PickerModel


class ComposerAndTagsTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_refresh_cannot_replace_newer_completion(self) -> None:
        started, release = asyncio.Event(), asyncio.Event()
        old = PickerModel("ac_arg", "old", [])
        new = PickerModel("ac_arg", "new", [])
        app = SimpleNamespace(
            _input_seq=1,
            picker=SimpleNamespace(model=old, show_model=Mock()),
            composer=SimpleNamespace(text="/attach a", cursor_index=lambda: 9),
        )

        async def delayed_picker(*args):
            started.set()
            await release.wait()
            return old

        with patch("tui.controllers.picker.build_slash_picker", side_effect=delayed_picker):
            refresh = asyncio.create_task(PickerController(app).refresh_open_ac_picker())
            await asyncio.wait_for(started.wait(), 2)
            app._input_seq += 1
            app.composer.text = "/attach b"
            app.picker.model = new
            release.set()
            await asyncio.wait_for(refresh, 2)
        app.picker.show_model.assert_not_called()

    def test_path_completion_ranks_directories_and_excludes_hidden_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "alpha-dir").mkdir()
            (root / ".hidden").touch()
            for i in range(20):
                (root / f"ALPHA-{i:02d}").touch()
            suggestions = path_completions(f"{root}{os.sep}alpha")
            self.assertEqual(suggestions[0][1], "directory")
            self.assertTrue(suggestions[0][0].endswith("alpha-dir/"))
            self.assertEqual(
                [Path(path).name for path, _ in suggestions[1:]],
                [f"ALPHA-{i:02d}" for i in range(11)],
            )
            self.assertNotIn(
                ".hidden", [Path(path).name for path, _ in path_completions(f"{root}{os.sep}")]
            )

    async def test_live_highlights_atomic_tag_deletion_and_contents_json_expansion(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT,
                    {"session": "tok"},
                )
                proj = await backend.projects.create(acc.key, "My Project")
                chat = await backend.chats.create(acc.key, title="Design Spec", project_id=proj.id)
                async for _ in backend.messages.send(chat.id, "hello spec"):
                    pass
                await backend.tags.set("concise", "Answer briefly.")

                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    comp = app.composer

                    # Valid /help gets highlighted; deleting a char reverts to plain text
                    comp.load_text("/help split")
                    comp._rebuild_highlights()
                    self.assertIn((0, 5, "cmd"), comp._highlights.get(0, []))
                    self.assertIn((5, 11, "arg"), comp._highlights.get(0, []))

                    comp.load_text("/hel split")
                    comp._rebuild_highlights()
                    self.assertEqual(comp._highlights.get(0, []), [])

                    # URL detection highlights link
                    self.assertEqual(find_urls("check https://example.com/docs now"), [(6, 30)])

                    # Accept a @project:"My Project"@chat:"Design Spec"@contents atom and expand it
                    tag_raw = '@project:"My Project"@chat:"Design Spec"@contents'
                    comp.load_text(f"Summarize {tag_raw} please")
                    comp.accepted_tag_raws.add(tag_raw)
                    atoms = comp.current_atoms()
                    self.assertEqual(len(atoms), 1)

                    expanded = await expand_tags_for_send(
                        comp.text,
                        atoms,
                        backend=backend,
                        account_key=acc.key,
                        active_chat_id=chat.id,
                    )
                    self.assertIn("```json", expanded)
                    self.assertIn("hello spec", expanded)

                    # Deleting inside any char of an accepted @ atom removes the entire atom atomically
                    comp.set_cursor_from_offset(atoms[0].start + 5)
                    await pilot.press("backspace")
                    self.assertNotIn("@project", comp.text)
                    self.assertEqual(comp.text, "Summarize  please")

                    # User custom @macro expansion
                    comp.load_text("@concise")
                    comp.accepted_tag_raws = {"@concise"}
                    macro_expanded = await expand_tags_for_send(
                        comp.text,
                        comp.current_atoms(),
                        backend=backend,
                        account_key=acc.key,
                        active_chat_id=chat.id,
                    )
                    self.assertEqual(macro_expanded, "Answer briefly.")

                    # Tab completes slash picker when open
                    comp.load_text("/the")
                    comp.set_cursor_from_offset(4)
                    await app.on_composer_widget_input_changed(comp.InputChanged(comp.text, 4))
                    await pilot.pause(0.08)
                    self.assertIsNotNone(app.picker.model)
                    await pilot.press("tab")
                    self.assertEqual(comp.text.strip(), "/theme")

                    # Esc priority stack clears picker before anything else
                    self.assertEqual(len(TagSegment("project", "My Project").kind), 7)
                    await pilot.press("escape")
                    self.assertIsNone(app.picker.model)

                    # Quote-aware @project:"My Project"@ chain detection & picker re-open prevention
                    q_chain = 'Use @project:"My Project"@'
                    parsed_q = active_at_query(q_chain, len(q_chain))
                    self.assertIsNotNone(parsed_q)
                    assert parsed_q is not None
                    self.assertEqual(parsed_q[1], '@project:"My Project"@')
                    at_chain_picker = await build_at_picker(app, q_chain, len(q_chain))
                    self.assertIsNotNone(at_chain_picker)
                    assert at_chain_picker is not None
                    self.assertEqual(at_chain_picker.mode, "ac_tag_chain")
                    self.assertEqual(at_chain_picker.items[0].id, "chat:")

                    # Accepted atom suppresses re-opening picker until user appends `@`
                    atom_only = '@project:"My Project"'
                    comp.accepted_tag_raws.add(atom_only)
                    self.assertIsNone(await build_at_picker(app, atom_only, len(atom_only)))

                    # Preserves existing accepted atom when user backspaces inside later text
                    two_text = f"{atom_only} and @chat:"
                    comp.load_text(two_text)
                    self.assertEqual(len(comp.current_atoms()), 1)

                    # Async slash arg completions: Tab chains /auth provider -> browser list;
                    # Enter runs immediately with optional defaults without forcing browser entry.
                    comp.load_text("/auth chat")
                    comp.set_cursor_from_offset(10)
                    await app.on_composer_widget_input_changed(comp.InputChanged(comp.text, 10))
                    await pilot.pause(0.05)
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    self.assertEqual([o.id for o in app.picker.model.items], ["chatgpt"])
                    await pilot.press("tab")
                    await pilot.pause()
                    self.assertEqual(comp.text, "/auth chatgpt ")
                    browser_picker = await build_slash_picker(app, comp.text, len(comp.text))
                    self.assertIsNotNone(browser_picker)
                    assert browser_picker is not None
                    self.assertEqual(browser_picker.items[0].id, "__default_browser__")
                    self.assertIn("chrome", [o.id for o in browser_picker.items])

                    # /auth login offers explicit providers (no 'all')
                    login_prov_picker = await build_slash_picker(app, "/auth login ", 12)
                    self.assertIsNotNone(login_prov_picker)
                    assert login_prov_picker is not None
                    self.assertEqual(
                        [o.id for o in login_prov_picker.items],
                        ["chatgpt", "gemini", "claude", "grok"],
                    )

                    # Pressing Down+Enter on provider runs without forcing optional [browser];
                    # pressing Enter WITHOUT Tab/navigation submits typed text without forcing completion!
                    from unittest.mock import AsyncMock, patch

                    with patch.object(
                        backend.accounts,
                        "auth_from_browser",
                        new=AsyncMock(side_effect=RuntimeError("mocked_run")),
                    ) as mock_auth:
                        comp.load_text("/auth chat")
                        comp.set_cursor_from_offset(10)
                        await app.on_composer_widget_input_changed(comp.InputChanged(comp.text, 10))
                        await pilot.pause(0.05)
                        await pilot.press("down")
                        await pilot.press("up")
                        await pilot.press("enter")
                        await pilot.pause()
                        mock_auth.assert_awaited_once()

                    # Typing `@` without Tab or Up/Down+Enter submits literal text without forcing tag completion
                    comp.load_text("contact @c")
                    comp.set_cursor_from_offset(10)
                    await pilot.pause()
                    await app.on_composer_widget_input_changed(comp.InputChanged(comp.text, 10))
                    for _ in range(30):
                        if app.picker.model is not None:
                            break
                        await pilot.pause(0.05)
                    self.assertIsNotNone(app.picker.model)
                    # Shortcuts (e.g. Ctrl+B sidebar) still work while autocomplete dropdown is open!
                    was_open = app.sidebar.is_open
                    await pilot.press("ctrl+b")
                    await pilot.pause()
                    self.assertNotEqual(app.sidebar.is_open, was_open)
                    await pilot.press("ctrl+b")
                    await pilot.pause()
                    # Pressing Enter without navigating submits literal "contact @c" instead of "@chat:"
                    with patch.object(app, "_send_prompt", new=AsyncMock()) as mock_send:
                        await pilot.press("enter")
                        await pilot.pause()
                        mock_send.assert_awaited_once()
                        self.assertEqual(mock_send.call_args.args[1], "contact @c")

                    # /model, /model <id> [effort], /effort, /search scope, and /attach path completions
                    model_p = await build_slash_picker(app, "/model ", 7)
                    self.assertIsNotNone(model_p)
                    effort_arg_p = await build_slash_picker(app, "/model gpt-5 ", 13)
                    self.assertIsNotNone(effort_arg_p)
                    assert effort_arg_p is not None
                    self.assertEqual([o.id for o in effort_arg_p.items], ["medium", "high"])
                    search_p = await build_slash_picker(app, "/search quantum ", 16)
                    self.assertIsNotNone(search_p)
                    assert search_p is not None
                    self.assertIn("artifacts", [o.id for o in search_p.items])
                    attach_p = await build_slash_picker(app, "/attach ", 8)
                    self.assertIsNotNone(attach_p)

                    # Esc dismisses /model <space> picker; backspace + re-space re-opens it cleanly
                    comp.load_text("/model ")
                    comp.set_cursor_from_offset(7)
                    await pilot.pause(0.05)
                    self.assertIsNotNone(app.picker.model)
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertIsNone(app.picker.model)

                    # CompletionCache returns cached results without re-hitting backend & invalidates cleanly
                    cache = CompletionCache(ttl=30.0)
                    first_projs = await cache.get_projects(backend, acc.key)
                    with patch.object(
                        backend.projects, "list", wraps=backend.projects.list
                    ) as p_spy:
                        cached_projs = await cache.get_projects(backend, acc.key)
                        self.assertEqual(cached_projs, first_projs)
                        p_spy.assert_not_called()
                    cache.invalidate("projects")
                    with patch.object(
                        backend.projects, "list", wraps=backend.projects.list
                    ) as p_spy2:
                        await cache.get_projects(backend, acc.key)
                        p_spy2.assert_awaited_once()

                    # ChatPaneView turn render cache populates for static turns and reuses cached lines
                    pane_view = app.grid.pane_views[app.workspace.focused_id]
                    await app.load_chat_into_pane(app.workspace.focused_id, chat.id)
                    if app.workspace.focused.loading_task is not None:
                        await app.workspace.focused.loading_task
                    app.sync_ui()
                    cache_len_before = len(pane_view._turn_cache)
                    self.assertGreater(cache_len_before, 0)
                    app.sync_ui()
                    self.assertEqual(len(pane_view._turn_cache), cache_len_before)
                    await pilot.press("backspace")
                    await pilot.press("space")
                    await pilot.pause(0.05)
                    self.assertIsNotNone(app.picker.model)
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertIsNone(app.picker.model)

                    # CompletionCache returns cached results without re-hitting backend & invalidates cleanly
                    cache = CompletionCache(ttl=30.0)
                    first_projs = await cache.get_projects(backend, acc.key)
                    with patch.object(
                        backend.projects, "list", wraps=backend.projects.list
                    ) as p_spy:
                        cached_projs = await cache.get_projects(backend, acc.key)
                        self.assertEqual(cached_projs, first_projs)
                        p_spy.assert_not_called()
                    cache.invalidate("projects")
                    with patch.object(
                        backend.projects, "list", wraps=backend.projects.list
                    ) as p_spy2:
                        await cache.get_projects(backend, acc.key)
                        p_spy2.assert_awaited_once()

                    # ChatPaneView turn render cache populates for static turns and reuses cached lines
                    pane_view = app.grid.pane_views[app.workspace.focused_id]
                    await app.load_chat_into_pane(app.workspace.focused_id, chat.id)
                    if app.workspace.focused.loading_task is not None:
                        await app.workspace.focused.loading_task
                    app.sync_ui()
                    cache_len_before = len(pane_view._turn_cache)
                    self.assertGreater(cache_len_before, 0)
                    app.sync_ui()
                    self.assertEqual(len(pane_view._turn_cache), cache_len_before)

    async def test_backtick_params_code_highlights_and_auto_wrap_height(self) -> None:
        from siopechat_backend import MessageRecord

        from tui.commands.completer import build_slash_picker
        from tui.commands.handlers import execute_command
        from tui.commands.registry import split_command_args
        from tui.commands.tags import format_tag_value, parse_tag_segments
        from tui.markdown import render_user_turn_lines
        from tui.theme import get_theme

        # 1. Backtick command arg parsing & auto-backticking even without spaces
        self.assertEqual(
            split_command_args("project-chat-open `My Proj` `ChatOne`"),
            ["project-chat-open", "My Proj", "ChatOne"],
        )
        for command, path in (
            (r"attach C:\Temp\hello.txt", r"C:\Temp\hello.txt"),
            (r'attach "C:\My Files\hello.txt"', r"C:\My Files\hello.txt"),
            (r"attach \\server\share\hello.txt", r"\\server\share\hello.txt"),
            (r"attach My\ Files/hello.txt", "My Files/hello.txt"),
        ):
            with self.subTest(command=command):
                self.assertEqual(split_command_args(command), ["attach", path])
        self.assertEqual(format_tag_value("Alpha"), "`Alpha`")
        segs = parse_tag_segments("@project:`Alpha`@chat:`Beta Two`")
        self.assertEqual(
            [(s.kind, s.value) for s in segs], [("project", "Alpha"), ("chat", "Beta Two")]
        )

        # 2. Sent user message renders ```python ... ``` as block & `code` inline without raw fences
        msg = MessageRecord(
            id="u1",
            chat_id="c1",
            ordinal=0,
            role="user",
            text="Run `a = 12`:\n```python\na = 12\n```",
        )
        rendered = "\n".join(
            ln.plain for ln in render_user_turn_lines(msg, 80, get_theme("amethyst"))
        )
        self.assertIn("python", rendered)
        self.assertIn("a = 12", rendered)
        self.assertNotIn("```", rendered)
        self.assertNotIn("`a = 12`", rendered)

        # 3. Composer live code highlighting + 1..4 line auto-wrap growth + backtick completion payloads
        registry = FakeProviderRegistry(stream_delay=0.005)
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT,
                    {"session": "tok"},
                    label="main",
                )
                proj = await backend.projects.create(acc.key, "SoloProj")
                await backend.chats.create(acc.key, title="SoloChat", project_id=proj.id)
                app = SiopeApp(backend)
                async with app.run_test(size=(90, 30)) as pilot:
                    await pilot.pause()

                    chat_ac = await build_slash_picker(app, "/chat-open ", len("/chat-open "))
                    self.assertIsNotNone(chat_ac)
                    assert chat_ac is not None
                    self.assertIn("/chat-open `SoloChat`", {o.payload for o in chat_ac.items})

                    await execute_command(app, "/project-chat-open `SoloProj` `SoloChat`")
                    await pilot.pause()
                    self.assertIsNotNone(app.workspace.focused.chat_id)

                    # Code block & inline code in composer keep raw backticks and apply syntax styles
                    app.composer.load_text("Check `x` and:\n```python\na = 12\n```")
                    await pilot.pause()
                    self.assertIn("`x`", app.composer.text)
                    self.assertIn("```python", app.composer.text)
                    self.assertTrue(
                        any(tag == "code" for _, _, tag in app.composer._highlights.get(0, []))
                    )
                    self.assertTrue(
                        any(
                            tag == "code_fence" for _, _, tag in app.composer._highlights.get(1, [])
                        )
                    )
                    self.assertTrue(
                        any(tag == "code_num" for _, _, tag in app.composer._highlights.get(2, []))
                    )

                    # Tab inserts 4 spaces inside text/code block when no completion picker is open,
                    # while keeping action/@tag completion priority when picker IS open.
                    app.composer.load_text("```python\n")
                    app.composer.set_cursor_from_offset(len(app.composer.text))
                    await pilot.press("tab")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "```python\n    ")

                    app.composer.load_text("/chat-op")
                    app.composer.set_cursor_from_offset(len("/chat-op"))
                    await pilot.pause(0.05)
                    self.assertIsNotNone(app.picker.model)
                    await pilot.press("tab")
                    await pilot.pause()
                    self.assertTrue(app.composer.text.startswith("/chat-open "))

                    # Up/Down input history cycles only when input is empty or on unmodified history item
                    app.picker.show_model(None)
                    app.composer.load_text("")
                    await pilot.pause()
                    app.composer.record_history("/help")
                    app.composer.record_history("first prompt")
                    app.composer.load_text("unsent draft")
                    app.composer.set_cursor_from_offset(len("unsent draft"))
                    await pilot.pause()
                    await pilot.press("up")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "unsent draft")
                    app.composer.load_text("")
                    await pilot.pause()
                    await pilot.press("up")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "first prompt")
                    await pilot.press("up")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "/help")
                    self.assertIsNone(app.picker.model)
                    await pilot.press("down")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "first prompt")
                    await pilot.press("down")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "")

                    # Soft-wrapped long single line grows composer height up to 4 lines, then caps at 4
                    app.composer.load_text("word " * 80)
                    await pilot.pause()
                    self.assertEqual(app.composer._last_height, 4)
                    app.composer.load_text("short")
                    await pilot.pause()
                    self.assertEqual(app.composer._last_height, 1)

                    # Word deletion: ctrl+backspace, ctrl+\x08, ctrl+\x7f, alt+backspace
                    # (ctrl+h is bound to /voice dictation by default)
                    from textual import events

                    app.composer.load_text("zero one two three four")
                    app.composer.set_cursor_from_offset(len(app.composer.text))
                    await pilot.press("ctrl+backspace")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "zero one two three ")
                    await app.composer._on_key(events.Key("ctrl+\x08", "\x08"))
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "zero one two ")
                    await app.composer._on_key(events.Key("ctrl+\x7f", "\x7f"))
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "zero one ")
                    await pilot.press("alt+backspace")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "zero ")

                    app.composer.load_text("alpha beta gamma")
                    app.composer.set_cursor_from_offset(0)
                    await pilot.press("ctrl+delete")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, " beta gamma")
                    await pilot.press("alt+delete")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, " gamma")

    def test_command_shortcut_normalization(self) -> None:
        from tui.shortcuts import normalize_key

        self.assertEqual(normalize_key("cmd+x"), "super+x")
        self.assertEqual(normalize_key("cmd+x h"), "ctrl+x h")
        self.assertEqual(normalize_key("command+shift+c"), "shift+super+c")

    def test_source_launcher_preserves_extended_key_parsing(self) -> None:
        env = os.environ.copy()
        env.pop("TEXTUAL_DISABLE_KITTY_KEY", None)
        launcher = Path(__file__).resolve().parents[1] / "siopechat.py"
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import runpy, sys, types\n"
                "def main():\n"
                "    from textual._xterm_parser import XTermParser\n"
                "    event, = XTermParser().feed('\\x1b[13;2;13u')\n"
                "    assert event.key == 'shift+enter'\n"
                "bootstrap = types.ModuleType('bootstrap')\n"
                "bootstrap.main = main\n"
                "sys.modules['bootstrap'] = bootstrap\n"
                "runpy.run_path(sys.argv[1], run_name='__main__')\n",
                str(launcher),
            ],
            env=env,
            check=True,
            timeout=10,
        )

    async def test_terminal_input_reaches_composer_and_shortcut_router(self) -> None:
        from unittest.mock import patch

        from textual._xterm_parser import XTermParser

        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp) as backend:
                app = SiopeApp(backend)
                async with app.run_test(size=(120, 40)) as pilot:
                    app.composer.focus()
                    await pilot.pause()
                    parser = XTermParser()
                    with patch.object(app.stream, "submit_composer") as submit:
                        for parts in (
                            ("\x1b[13;", "2u"),  # Kitty sequence split across reads
                            ("\x1b[57441;2u\x1b[13;2;13u",),  # Konsole with associated text
                            ("\x1b[27;2;13~",),  # xterm modifyOtherKeys
                            ("\x1b[13;9u",),  # Command+Enter
                            ("\n",),  # legacy terminal fallback
                        ):
                            with self.subTest(parts=parts):
                                app.composer.load_text("first")
                                app.composer.set_cursor_from_offset(5)
                                for chunk in parts:
                                    for event in parser.feed(chunk):
                                        app.post_message(event)
                                await pilot.pause()
                                self.assertEqual(app.composer.text, "first\n")
                                submit.assert_not_awaited()

                        for event in parser.feed("\r"):
                            app.post_message(event)
                        await pilot.pause()
                        submit.assert_awaited_once_with("first\n")

                    for prefix in ("\x18", "\x1b[27;5;120~", "\x1b[120;5;24u", "\x1b[120;9u"):
                        with self.subTest(prefix=prefix):
                            for event in parser.feed(prefix):
                                app.post_message(event)
                            await pilot.pause()
                            self.assertEqual(app._chord_prefix, "ctrl+x")
                            app.composer.blur()
                            await pilot.press("escape")
                            self.assertIsNone(app._chord_prefix)
                            app.composer.focus()
                            await pilot.pause()


if __name__ == "__main__":
    unittest.main()
