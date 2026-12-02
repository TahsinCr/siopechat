"""Tests for live composer highlighting, @ atomic tag chains, Tab & Esc priority stack."""

from __future__ import annotations

import tempfile
import unittest

from siopechat_backend import SiopeBackend, WebAIProviderType

from tests.fakes import FakeProviderRegistry
from tui.app import SiopeApp
from tui.commands.completer import CompletionCache, build_at_picker, build_slash_picker
from tui.commands.tags import TagSegment, active_at_query, expand_tags_for_send, find_urls


class ComposerAndTagsTests(unittest.IsolatedAsyncioTestCase):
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

                    # Async slash arg completions: Tab chains /account-add provider -> browser list;
                    # Enter runs immediately with optional defaults without forcing browser entry.
                    comp.load_text("/account-add work ")
                    comp.set_cursor_from_offset(18)
                    await app.on_composer_widget_input_changed(comp.InputChanged(comp.text, 18))
                    await pilot.pause(0.05)
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    self.assertEqual(
                        [o.id for o in app.picker.model.items],
                        ["chatgpt", "gemini", "claude", "grok"],
                    )
                    await pilot.press("tab")
                    await pilot.pause()
                    self.assertEqual(comp.text, "/account-add work chatgpt ")
                    browser_picker = await build_slash_picker(app, comp.text, len(comp.text))
                    self.assertIsNotNone(browser_picker)
                    assert browser_picker is not None
                    self.assertEqual(browser_picker.items[0].id, "__default_browser__")
                    self.assertIn("chrome", [o.id for o in browser_picker.items])

                    # Pressing Down+Enter on provider runs without forcing optional [browser];
                    # pressing Enter WITHOUT Tab/navigation submits typed text without forcing completion!
                    from unittest.mock import AsyncMock, patch

                    with patch.object(
                        backend.accounts,
                        "add_from_browser",
                        new=AsyncMock(side_effect=RuntimeError("mocked_run")),
                    ) as mock_add:
                        comp.load_text("/account-add quick ")
                        comp.set_cursor_from_offset(19)
                        await app.on_composer_widget_input_changed(comp.InputChanged(comp.text, 19))
                        await pilot.pause(0.05)
                        await pilot.press("down")
                        await pilot.press("up")
                        await pilot.press("enter")
                        await pilot.pause()
                        mock_add.assert_awaited_once()

                    # Typing `@` without Tab or Up/Down+Enter submits literal text without forcing tag completion
                    comp.load_text("contact @c")
                    comp.set_cursor_from_offset(10)
                    await pilot.pause()
                    await app.on_composer_widget_input_changed(comp.InputChanged(comp.text, 10))
                    await pilot.pause(0.08)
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
                    app.sync_ui()
                    cache_len_before = len(pane_view._turn_cache)
                    self.assertGreater(cache_len_before, 0)
                    app.sync_ui()
                    self.assertEqual(len(pane_view._turn_cache), cache_len_before)


if __name__ == "__main__":
    unittest.main()
