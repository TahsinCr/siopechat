"""Tests for parent/child /help, selection mode, /branch, /search confirmation, and /account-add."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from siopechat_backend import SiopeBackend, WebAIProviderType

from tests.fakes import FakeProviderRegistry
from tui.app import SiopeApp
from tui.commands.handlers import HANDLERS, execute_command
from tui.commands.registry import COMMANDS
from tui.lang import load_language
from tui.shortcuts import (
    DEFAULT_ALL_SHORTCUTS,
    ShortcutManager,
    locked_action_for_key,
    normalize_key,
)


class CommandsAndSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_chat_picker_does_not_truncate_completion_catalog(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from tui.commands.completer import CompletionCache

        records = tuple(range(50))
        read = AsyncMock(
            side_effect=lambda _, *, limit, sync: SimpleNamespace(items=records[:limit])
        )
        backend = SimpleNamespace(chats=SimpleNamespace(list=read))
        cache = CompletionCache()
        self.assertEqual(await cache.get_chats(backend, "account", limit=25), records[:25])
        self.assertEqual(await cache.get_chats(backend, "account", limit=5000), records)
        read.assert_awaited_once_with("account", limit=5000, sync=False)

    async def test_help_selection_search_artifacts_and_account_dedupe(self) -> None:
        os.environ["SIOPECHAT_NO_BROWSER"] = "1"
        registry = FakeProviderRegistry(stream_delay=0.005)
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT,
                    {"session": "tok1"},
                    label="personal",
                )
                chat = await backend.chats.create(acc.key, title="Demo Session")
                local_file = Path(tmp) / "hello.txt"
                local_file.write_text("hi\n", encoding="utf-8")

                app = SiopeApp(backend)
                async with app.run_test(size=(130, 40)) as pilot:
                    await pilot.pause()

                    # On start screen with no chat loaded, /help hides mascot and opens overview
                    app.workspace.focused.chat_id = None
                    app.workspace.focused.messages.clear()
                    await execute_command(app, "/help")
                    card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(card)
                    assert card is not None
                    self.assertIn("/project", card.body)
                    self.assertNotIn("/project-list\n", card.body)  # children nested under parent!

                    await execute_command(app, "/help project-list")
                    detail_card = app.workspace.focused.ephemeral_card
                    assert detail_card is not None
                    self.assertIn("/project-list", detail_card.body)

                    # Load chat, attach file, send prompt, and wait for completion
                    await app.load_chat_into_pane(app.workspace.focused_id, chat.id)
                    if task := app.workspace.focused.loading_task:
                        await task
                    await execute_command(app, f"/attach {local_file}")
                    self.assertEqual(len(app.workspace.focused.pending_attachments), 1)
                    await app._send_prompt(app.workspace.focused, "Explain entanglement")
                    await asyncio.gather(*app.streams._tasks.get(chat.id, ()))
                    await pilot.pause()

                    turns = app.workspace.focused.turns()
                    self.assertEqual(len(turns), 1)

                    # Branch without selection auto-enters selection mode and waits for Enter
                    await execute_command(app, "/branch Forked Demo")
                    self.assertEqual(app.workspace.focused.selected_turn_index, 0)
                    self.assertEqual(app.workspace.focused.pending_action, "branch")
                    await pilot.press("enter")
                    await asyncio.sleep(0.05)
                    if app.workspace.focused.loading_task is not None:
                        await app.workspace.focused.loading_task
                    self.assertEqual(app.workspace.focused.chat_title, "Forked Demo")

                    # Switch back to Demo Session via /chat-open, test /artifact-open & /chat-download
                    await execute_command(app, "/chat-open Demo Session")
                    self.assertEqual(app.workspace.focused.loading_source, "db")
                    if app.workspace.focused.loading_task is not None:
                        await app.workspace.focused.loading_task
                    self.assertIsNone(app.workspace.focused.loading_source)
                    await execute_command(app, "/artifact-open snippet.py")
                    art_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(art_card)
                    assert art_card is not None
                    self.assertEqual(art_card.kind, "preview")
                    self.assertIn("print('hello')", art_card.body)

                    await execute_command(app, "/chat-download")
                    self.assertTrue((backend.paths.downloads_dir / "Demo Session.json").exists())

                    # Selection stays pinned while sending a second prompt below!
                    await execute_command(app, "/select 0")
                    self.assertEqual(app.workspace.focused.selected_turn_index, 0)
                    await app._send_prompt(app.workspace.focused, "Follow up question")
                    await asyncio.gather(*app.streams._tasks.get(chat.id, ()))
                    self.assertEqual(app.workspace.focused.selected_turn_index, 0)
                    self.assertEqual(len(app.workspace.focused.turns()), 2)

                    # /search source opens non-selectable question + Yes/No confirmation
                    await execute_command(app, "/search example.com sources")
                    self.assertIsNotNone(app.picker.model)
                    await pilot.press("enter")
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    self.assertEqual(app.picker.model.mode, "confirm")
                    self.assertIsNotNone(app.picker.model.question)
                    self.assertEqual([i.kind for i in app.picker.model.items], ["yes", "no"])
                    await pilot.press("enter")  # Accept Yes
                    self.assertIsNone(app.picker.model)

                    # Duplicate session warning on /account-add when same cookies detected
                    from unittest.mock import patch

                    from siopechat_backend import DuplicateSessionError

                    with patch.object(
                        backend.accounts,
                        "add_from_cookies",
                        side_effect=DuplicateSessionError(
                            "dup", existing_account_key="chatgpt:personal"
                        ),
                    ):
                        await execute_command(app, "/account-add work chatgpt ./cookies.json")
                        self.assertIn("chatgpt:personal", app.status_bar._toast)

                    # Up/Down arrow navigation in response selection mode while composer has focus
                    comp = app.composer
                    comp.load_text("")
                    await execute_command(app, "/select 1")
                    self.assertEqual(app.workspace.focused.selected_turn_index, 1)
                    await pilot.press("up")
                    self.assertEqual(app.workspace.focused.selected_turn_index, 0)
                    await pilot.press("down")
                    self.assertEqual(app.workspace.focused.selected_turn_index, 1)

                    # Triggering /copy outside selection enters selection, confirms on Enter, and exits selection
                    await execute_command(app, "/select")
                    self.assertIsNone(app.workspace.focused.selected_turn_index)
                    copied: list[str] = []
                    with patch.object(app, "copy_to_clipboard", side_effect=copied.append):
                        await execute_command(app, "/copy prompt")
                        self.assertEqual(app.workspace.focused.selected_turn_index, 1)
                        self.assertEqual(app.workspace.focused.pending_action, "copy")
                        await pilot.press("up")
                        self.assertEqual(app.workspace.focused.selected_turn_index, 0)
                        await pilot.press("enter")
                        await pilot.pause()
                        self.assertIsNone(app.workspace.focused.selected_turn_index)
                        self.assertIsNone(app.workspace.focused.pending_action)
                        self.assertEqual(copied[-1], "Explain entanglement")

                        await execute_command(app, "/select 0")
                        await execute_command(app, "/copy")
                        self.assertIsNone(app.workspace.focused.selected_turn_index)
                        self.assertIn("entanglement", copied[-1].lower())

                        await execute_command(app, "/select 0")
                        await execute_command(app, "/copy think")
                        self.assertIsNone(app.workspace.focused.selected_turn_index)
                        self.assertEqual(copied[-1], "Thinking...")

                    # /project-delete on non-existent project must NOT delete existing project
                    proj = await backend.projects.create(acc.key, "KeepMe")
                    await execute_command(app, "/project-delete NonExistentProj")
                    self.assertIn("not found", app.status_bar._toast.lower())
                    remaining_projs = await backend.projects.list(acc.key)
                    self.assertTrue(any(p.id == proj.id for p in remaining_projs))

                    # /account opens interactive account picker & /pane-focus switches split panes
                    acc2 = await backend.accounts.add_from_cookies(
                        WebAIProviderType.CLAUDE,
                        {"session": "tok2"},
                        label="work",
                    )
                    # Give claude:work a distinct model id so cross-account /model behavior is verified
                    from webaiprovider import EffortRef, EffortSet, ModelRef

                    prov2 = await backend.accounts.provider_for(acc2.key)
                    prov2.models._models = [  # type: ignore[attr-defined]
                        ModelRef(
                            provider="claude",
                            id="claude-sonnet-4",
                            name="Claude Sonnet 4",
                            efforts=EffortSet.from_refs(
                                (
                                    EffortRef(
                                        provider="claude",
                                        model_id="claude-sonnet-4",
                                        id="standard",
                                        name="Standard",
                                        rank=1,
                                    ),
                                    EffortRef(
                                        provider="claude",
                                        model_id="claude-sonnet-4",
                                        id="extended",
                                        name="Extended",
                                        rank=2,
                                    ),
                                )
                            ),
                        )
                    ]
                    await app._refresh_accounts_cache()

                    # New empty pane -> /model lists ALL enabled accounts' models!
                    await execute_command(app, "/panel-split-h")
                    empty_pane = app.workspace.focused
                    self.assertEqual(len(empty_pane.messages), 0)
                    await execute_command(app, "/model")
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    listed_ids = {opt.id for opt in app.picker.model.items}
                    self.assertIn(f"{acc.key}:gpt-5", listed_ids)
                    self.assertIn(f"{acc2.key}:claude-sonnet-4", listed_ids)
                    app.picker.show_model(None)

                    # `/model claude-sonnet-4 extended` switches account on empty pane + sets optional effort
                    await execute_command(app, "/model claude-sonnet-4 extended")
                    self.assertEqual(app.workspace.focused.account_key, acc2.key)
                    self.assertEqual(app.workspace.focused.model, "claude-sonnet-4")
                    self.assertEqual(app.workspace.focused.effort, "extended")
                    # Omitting optional [effort] picks provider default
                    await execute_command(app, "/model gpt-5")
                    self.assertEqual(app.workspace.focused.account_key, acc.key)
                    self.assertEqual(app.workspace.focused.model, "gpt-5")
                    self.assertEqual(app.workspace.focused.effort, "medium")

                    # /pane-focus 0 has 2 messages from chat -> /model shows ONLY that provider's models!
                    await execute_command(app, "/pane-focus 0")
                    self.assertGreater(len(app.workspace.focused.messages), 0)
                    await execute_command(app, "/model")
                    assert app.picker.model is not None
                    restricted_ids = {opt.id for opt in app.picker.model.items}
                    self.assertIn(f"{acc.key}:gpt-5", restricted_ids)
                    self.assertNotIn(f"{acc2.key}:claude-sonnet-4", restricted_ids)
                    app.picker.show_model(None)

                    # /account switcher
                    await execute_command(app, "/account")
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    self.assertEqual(app.picker.model.mode, "account")
                    await pilot.press("down")
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertEqual(app.workspace.focused.account_key, acc2.key)

                    # /sync <account> syncs that specific account
                    await execute_command(app, "/sync personal")
                    self.assertIn(acc.key, app.status_bar._toast)

                    # /auth updates existing providers and adds missing authenticated providers
                    from siopechat_backend import AccountInfo

                    async def _fake_auth_browser(prov: str, *, label: str = "default", **kw: Any):
                        if prov in {"gemini", "grok"}:
                            return AccountInfo(
                                key=f"{prov}:{label}",
                                provider=prov,
                                label=label,
                                enabled=True,
                                authenticated=True,
                                session_state="authenticated",
                            )
                        raise RuntimeError("no cookies")

                    async def _fake_update_creds(key: str, **kw: Any):
                        prov = key.split(":", 1)[0]
                        return AccountInfo(
                            key=key,
                            provider=prov,
                            label=key.split(":", 1)[-1],
                            enabled=True,
                            authenticated=True,
                            session_state="authenticated",
                        )

                    async def _fake_auth_all(
                        provider: str = "all",
                        *,
                        browser: str | None = None,
                        profile: str | None = None,
                    ):
                        if provider == "all":
                            return {
                                "added": [
                                    AccountInfo(
                                        key="gemini:gemini",
                                        provider="gemini",
                                        label="gemini",
                                        enabled=True,
                                        authenticated=True,
                                        session_state="authenticated",
                                    ),
                                    AccountInfo(
                                        key="grok:grok",
                                        provider="grok",
                                        label="grok",
                                        enabled=True,
                                        authenticated=True,
                                        session_state="authenticated",
                                    ),
                                ],
                                "updated": [acc, acc2],
                                "errors": [],
                            }
                        return {"added": [], "updated": [acc], "errors": []}

                    with patch.object(
                        backend.accounts,
                        "auth_from_browser",
                        side_effect=_fake_auth_all,
                    ) as auth_mock:
                        await execute_command(app, "/auth")
                        auth_mock.assert_called_with("all", browser=None, profile=None)
                        self.assertIn("gemini:gemini", app.status_bar._toast)

                        await execute_command(app, "/auth chatgpt")
                        auth_mock.assert_called_with("chatgpt", browser=None, profile=None)

                        await execute_command(app, "/auth all chrome Profile 1")
                        auth_mock.assert_called_with("all", browser="chrome", profile="Profile 1")

                    # Customizable pane navigation shortcut + persistent clear
                    await execute_command(app, "/shortcut-edit pane_next ctrl+j")
                    self.assertEqual(app.shortcuts.key_for("pane_next"), "ctrl+j")
                    await execute_command(app, "/shortcut-edit pane_next clear")
                    self.assertEqual(app.shortcuts.key_for("pane_next"), "")
                    saved_sc = backend.settings.get().extra.get("shortcuts", {})
                    self.assertEqual(saved_sc.get("pane_next"), "")

                    # Picker navigation works even if focus is not on composer (e.g. after click)
                    await execute_command(app, "/model")
                    self.assertIsNotNone(app.picker.model)
                    app.set_focus(None)
                    await pilot.press("down")
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertIsNone(app.picker.model)

                    # Closed StreamManager ignores late stream starts instead of raising RuntimeError
                    await app.streams.cancel_all()
                    app.streams.start_stream(
                        "closed_cid",
                        lambda: None,
                        on_update=lambda *a: None,
                        on_done=lambda *a, **kw: None,
                        on_error=lambda *a: None,
                    )

    def test_handler_and_en_tr_ru_command_localization_parity(self) -> None:
        cmd_names = [c.name for c in COMMANDS]
        self.assertEqual(set(cmd_names), set(HANDLERS.keys()))
        bundles = {loc: load_language(loc) for loc in ("en", "tr", "ru")}
        for loc, bundle in bundles.items():
            for name in cmd_names:
                doc = bundle.cmd(name)
                self.assertTrue(doc.desc, f"Missing description for /{name} in {loc}.json")
                self.assertNotEqual(
                    doc.desc, name, f"Fell back to command id for /{name} in {loc}.json"
                )

    def test_shortcut_manager_o1_index_and_reset_defaults(self) -> None:
        mgr = ShortcutManager.from_settings_extra({})
        self.assertEqual(mgr.action_for_key("ctrl+b"), "sidebar")
        ok, nk = mgr.assign("sidebar", "alt+s")
        self.assertTrue(ok)
        self.assertEqual(nk, "alt+s")
        self.assertIsNone(mgr.action_for_key("ctrl+b"))
        self.assertEqual(mgr.action_for_key("alt+s"), "sidebar")
        mgr.reset_defaults()
        self.assertEqual(mgr.action_to_key, DEFAULT_ALL_SHORTCUTS)
        self.assertEqual(mgr.action_for_key("ctrl+b"), "sidebar")
        # Locked system, F1/F2, ctrl+x 0..9 pane-index, ctrl+x s swap, and alt+dir cannot be overwritten
        for locked_key in ("ctrl+x 0", "ctrl+x s", "f1", "f2", "alt+left"):
            ok_locked, _ = mgr.assign("sidebar", locked_key)
            self.assertFalse(ok_locked)
        # Only ctrl+x <key> combos are allowed; other chord prefixes are rejected
        ok_bad_chord, _ = mgr.assign("sidebar", "ctrl+k h")
        self.assertFalse(ok_bad_chord)
        ok_good_chord, nk_chord = mgr.assign("sidebar", "ctrl+x b")
        self.assertTrue(ok_good_chord)
        self.assertEqual(nk_chord, "ctrl+x b")
        # ctrl+z is free for undo/redo in composer
        ok_z, _ = mgr.assign("sidebar", "ctrl+z")
        self.assertTrue(ok_z)
        self.assertEqual(normalize_key('ctrl+"'), "ctrl+quotation_mark")
        self.assertEqual(mgr.action_for_key("ctrl+n"), "model")
        self.assertEqual(mgr.action_for_key("ctrl+e"), "effort")
        self.assertEqual(mgr.action_for_key("ctrl+x h"), "panel-split-h")
        self.assertIsNone(mgr.action_for_key("ctrl+x p"))
        self.assertEqual(mgr.action_for_key("ctrl+x up"), "chat-top")
        self.assertEqual(mgr.action_for_key("ctrl+x down"), "chat-bottom")
        self.assertEqual(mgr.action_for_key("ctrl+up"), "chat-prev")
        self.assertEqual(mgr.action_for_key("ctrl+down"), "chat-next")
        # Assigning a key already used by another action must fail with conflict_for
        self.assertEqual(mgr.conflict_for("sidebar", "ctrl+n"), "model")
        ok_conflict, msg_conflict = mgr.assign("sidebar", "ctrl+n")
        self.assertFalse(ok_conflict)
        self.assertIn("model", msg_conflict)
        # ctrl+x 0..9 fallback maps to pane_index:0..9 and ctrl+x s maps to pane_swap
        self.assertEqual(locked_action_for_key("ctrl+x 0"), "pane_index:0")
        self.assertEqual(locked_action_for_key("ctrl+x 9"), "pane_index:9")
        self.assertEqual(locked_action_for_key("ctrl+x s"), "pane_swap")
        # LanguageBundle.t(msg_key, /, **fmt) must accept key= formatting param
        tr_bundle = load_language("tr")
        self.assertIn("ctrl+z", tr_bundle.t("shortcut_bound_toast", action="sidebar", key="ctrl+z"))
        self.assertIn(
            "model", tr_bundle.t("shortcut_conflict_toast", key="ctrl+n", existing="model")
        )

    async def test_new_actions_accounts_projects_downloads_tools_and_older(self) -> None:
        registry = FakeProviderRegistry(stream_delay=0.005)
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT,
                    {"session": "tok1"},
                    label="main",
                )
                proj = await backend.projects.create(acc.key, "DocsProj")
                spec_file = Path(tmp) / "spec.md"
                spec_file.write_text("# Spec\n", encoding="utf-8")
                await backend.projects.add_attachment(proj.id, spec_file, name="spec.md")

                chat = await backend.chats.create(acc.key, title="Paged Chat")
                for idx in range(5):
                    async for _ in backend.messages.send(chat.id, f"msg {idx}"):
                        pass

                app = SiopeApp(backend)
                async with app.run_test(size=(130, 40)) as pilot:
                    await pilot.pause()

                    # /tool sets and clears pane.active_tool
                    await execute_command(app, "/tool web")
                    self.assertEqual(app.workspace.focused.active_tool, "web")
                    await execute_command(app, "/tool none")
                    self.assertIsNone(app.workspace.focused.active_tool)

                    # /account-status, /account-verify & /account-update
                    await execute_command(app, "/account-status main")
                    self.assertIn(acc.key, app.status_bar._toast)
                    await execute_command(app, "/account-verify main")
                    self.assertIn(acc.key, app.status_bar._toast)
                    await execute_command(app, '/account-update main "Primary GPT"')
                    self.assertIn("Primary GPT", app.status_bar._toast)

                    # /project-files & /project-detach
                    await execute_command(app, "/project-files DocsProj")
                    pf_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(pf_card)
                    assert pf_card is not None
                    self.assertIn("spec.md", pf_card.body)
                    await execute_command(app, "/project-detach DocsProj spec.md")
                    self.assertEqual(await backend.projects.list_attachments(proj.id), ())

                    # /chat-download markdown -> /artifact-download -> /download-list -> /download-remove
                    await app.load_chat_into_pane(app.workspace.focused_id, chat.id)
                    if app.workspace.focused.loading_task is not None:
                        await app.workspace.focused.loading_task
                    await execute_command(app, "/chat-download markdown")
                    self.assertTrue((backend.paths.downloads_dir / "Paged Chat.md").exists())
                    await execute_command(app, "/artifact-download snippet.py")
                    await execute_command(app, "/download-list")
                    dl_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(dl_card)
                    assert dl_card is not None
                    self.assertIn("snippet.py", dl_card.body)
                    dls = await backend.downloads.list_downloads()
                    self.assertGreaterEqual(len(dls), 1)
                    dl_id = dls[0].id
                    await execute_command(app, f"/download-remove {dl_id}")
                    self.assertEqual(await backend.downloads.list_downloads(), ())

                    # /chat-older loads prior page when has_older=True
                    pane = app.workspace.focused
                    win = await backend.chats.open(chat.id, limit=2, auto_prepare=False)
                    pane.messages = list(win.messages)
                    pane.has_older = win.has_older
                    pane.oldest_ordinal = win.oldest_ordinal
                    self.assertTrue(pane.has_older)
                    before_count = len(pane.messages)
                    await execute_command(app, "/chat-older")
                    self.assertGreater(len(pane.messages), before_count)

                    # /shortcut-reset restores default bindings persistently
                    await execute_command(app, "/shortcut-edit sidebar alt+x")
                    self.assertEqual(app.shortcuts.key_for("sidebar"), "alt+x")
                    await execute_command(app, "/shortcut-reset")
                    self.assertEqual(app.shortcuts.key_for("sidebar"), "ctrl+b")

                    # /shortcut-edit lists system shortcuts as disabled + unassigned actions
                    await execute_command(app, "/shortcut-edit")
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    locked_opts = [o for o in app.picker.model.items if o.disabled]
                    self.assertTrue(any("ctrl+x 0..9" in o.label for o in locked_opts))
                    self.assertTrue(any("ctrl+x" in o.label for o in locked_opts))
                    self.assertTrue(any(o.id == "model" for o in app.picker.model.items))
                    app.picker.show_model(None)

                    # /shortcut and /shortcut-list render complete /help-style card in chat without [locked]
                    await execute_command(app, "/shortcut")
                    sc_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(sc_card)
                    assert sc_card is not None
                    self.assertEqual(sc_card.kind, "help")
                    self.assertNotIn("[locked]", sc_card.body)
                    self.assertIn("ctrl+x 0..9", sc_card.body)
                    self.assertIn("/model", sc_card.body)
                    self.assertIn("/sidebar", sc_card.body)

                    # Pressing Esc while composer is focused closes /shortcut or /help ephemeral cards
                    app.composer.focus()
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertIsNone(app.workspace.focused.ephemeral_card)

                    # Turkish localization translates shortcut descriptions while preserving keys & commands
                    await execute_command(app, "/lang tr")
                    await execute_command(app, "/shortcut-list")
                    tr_card = app.workspace.focused.ephemeral_card
                    assert tr_card is not None
                    self.assertIn("Klavye Kısayolları", tr_card.body)
                    self.assertIn("ctrl+x 0..9", tr_card.body)
                    self.assertIn("/shortcut-edit", tr_card.body)
                    await execute_command(app, "/lang en")

                    # Interactive key capture via `/shortcut-edit model`: press key -> Esc retry -> press key -> Enter confirm
                    await execute_command(app, "/shortcut-edit model")
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    self.assertEqual(app.picker.model.mode, "shortcut_capture")
                    await pilot.press("ctrl+k")
                    await pilot.pause()
                    self.assertIn("ctrl+k", app.picker.model.question or "")
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertIsNotNone(app.picker.model)
                    self.assertNotIn("ctrl+k", app.picker.model.question or "")
                    await pilot.press("ctrl+n")
                    await pilot.pause()
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertIsNone(app.picker.model)
                    self.assertEqual(app.shortcuts.key_for("model"), "ctrl+n")

                    # Ctrl+R toggles prompt collapsing and Ctrl+X r toggles thinking independently
                    prev_th = app.show_thinking
                    prev_cp = app.workspace.focused.collapse_prompts
                    await pilot.press("ctrl+r")
                    await pilot.pause()
                    self.assertEqual(app.workspace.focused.collapse_prompts, not prev_cp)
                    self.assertEqual(app.show_thinking, prev_th)
                    await pilot.press("ctrl+x", "r")
                    await pilot.pause()
                    self.assertEqual(app.show_thinking, not prev_th)
                    self.assertEqual(app.workspace.focused.collapse_prompts, not prev_cp)

                    # Long user prompts render right-aligned shortcut hint below the prompt strip
                    from siopechat_backend import MessageRecord

                    from tui.markdown.blocks import render_turn_pair_lines

                    long_u = MessageRecord(
                        id="u_long",
                        chat_id="c1",
                        ordinal=0,
                        role="user",
                        text="First line of prompt\nSecond line of prompt",
                    )
                    ai_r = MessageRecord(
                        id="a_r",
                        chat_id="c1",
                        ordinal=1,
                        role="assistant",
                        text="Answer",
                    )
                    rendered_collapsed = render_turn_pair_lines(
                        0,
                        long_u,
                        [ai_r],
                        50,
                        app.app_theme,
                        collapse_prompts=True,
                        prompt_expand_hint="ctrl+r to expand",
                        prompt_collapse_hint="ctrl+r to collapse",
                    )
                    hint_rows = [
                        ln.plain for ln in rendered_collapsed if "ctrl+r to expand" in ln.plain
                    ]
                    self.assertEqual(len(hint_rows), 1)
                    self.assertTrue(hint_rows[0].endswith("ctrl+r to expand"))
                    self.assertEqual(len(hint_rows[0]), 50)

                    rendered_expanded = render_turn_pair_lines(
                        0,
                        long_u,
                        [ai_r],
                        50,
                        app.app_theme,
                        collapse_prompts=False,
                        prompt_expand_hint="ctrl+r to expand",
                        prompt_collapse_hint="ctrl+r to collapse",
                    )
                    self.assertTrue(
                        any(ln.plain.endswith("ctrl+r to collapse") for ln in rendered_expanded)
                    )

                    # Ctrl+Left/Right move by word in composer without changing effort
                    app.composer.load_text("hello world")
                    app.composer.set_cursor_from_offset(len("hello world"))
                    await pilot.press("ctrl+left")
                    await pilot.pause()
                    self.assertLess(app.composer.cursor_offset_index(), len("hello world"))
                    app.composer.load_text("")

                    # Ctrl+X h splits horizontally, Ctrl+X 0 / Ctrl+X 1 switch panes,
                    # /panel-move & ctrl+x s swap panels, Esc cancels swap, Ctrl+X w closes
                    await pilot.press("ctrl+x", "h")
                    await pilot.pause()
                    pane_ids = app.workspace.pane_ids()
                    self.assertEqual(len(pane_ids), 2)
                    await pilot.press("ctrl+x", "0")
                    await pilot.pause()
                    self.assertEqual(app.workspace.focused_id, pane_ids[0])
                    await pilot.press("ctrl+x", "1")
                    await pilot.pause()
                    self.assertEqual(app.workspace.focused_id, pane_ids[1])

                    # /panel-move 0 1 swaps panes and keeps source pane focused
                    await execute_command(app, "/panel-move 0 1")
                    await pilot.pause()
                    self.assertEqual(app.workspace.pane_ids(), [pane_ids[1], pane_ids[0]])
                    self.assertEqual(app.workspace.focused_id, pane_ids[0])

                    # ctrl+x s enters swap mode (keeps active pane focused), Esc cancels cleanly
                    await pilot.press("ctrl+x", "s")
                    await pilot.pause()
                    self.assertEqual(app._swap_source_pane_id, pane_ids[0])
                    self.assertEqual(app.workspace.focused_id, pane_ids[0])
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertIsNone(app._swap_source_pane_id)

                    # ctrl+x s followed by ctrl+x 0 swaps pane #1 (focused) with pane #0
                    await pilot.press("ctrl+x", "s")
                    await pilot.pause()
                    await pilot.press("ctrl+x", "0")
                    await pilot.pause(0.05)
                    self.assertIsNone(app._swap_source_pane_id)
                    self.assertEqual(app.workspace.pane_ids(), pane_ids)
                    self.assertEqual(app.workspace.focused_id, pane_ids[0])

                    await pilot.press("ctrl+x", "w")
                    await pilot.pause()
                    self.assertEqual(len(app.workspace.panes), 1)

                    # F1 (/help), F2 (/shortcut), F3 (/account-list), and arg-prefill shortcuts (ctrl+o / ctrl+x o / ctrl+f)
                    await pilot.press("f1")
                    await pilot.pause()
                    self.assertIsNotNone(app.workspace.focused.ephemeral_card)
                    await pilot.press("f2")
                    await pilot.pause()
                    assert app.workspace.focused.ephemeral_card is not None
                    self.assertIn("ctrl+x 0..9", app.workspace.focused.ephemeral_card.body)
                    await pilot.press("f3")
                    await pilot.pause()
                    assert app.workspace.focused.ephemeral_card is not None
                    self.assertEqual(app.workspace.focused.ephemeral_card.title, "Accounts")
                    await pilot.press("escape")
                    await pilot.pause()

                    await pilot.press("ctrl+o")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "/chat-open ")
                    await pilot.press("ctrl+x", "o")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "/project-chat-open ")
                    await pilot.press("ctrl+p")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "/project-chat-new ")
                    await execute_command(app, "/project-chat-new DocsProj")
                    await pilot.pause(0.1)
                    self.assertEqual(app.workspace.focused.project_id, proj.id)
                    self.assertEqual(app.workspace.focused.project_name, "DocsProj")
                    await execute_command(app, "/chat-new")
                    await pilot.pause(0.1)
                    self.assertIsNone(app.workspace.focused.project_id)
                    self.assertIsNone(app.workspace.focused.project_name)
                    await pilot.press("ctrl+f")
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "/search ")
                    app.composer.load_text("")

                    # /chat-list splits chats into Project Chats and General Chats sections
                    await backend.chats.create(acc.key, title="Proj Chat Item", project_id=proj.id)
                    await execute_command(app, "/chat-list")
                    cl_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(cl_card)
                    assert cl_card is not None
                    self.assertIn("Project Chats", cl_card.body)
                    self.assertIn("General Chats", cl_card.body)
                    self.assertIn("Proj Chat Item", cl_card.body)
                    self.assertIn("DocsProj", cl_card.body)

                    # Ctrl+X combos never leak characters into composer
                    app.composer.load_text("")
                    await pilot.press(
                        "ctrl+x", "1", "ctrl+x", "9", "ctrl+x", "up", "ctrl+x", "down"
                    )
                    await pilot.pause()
                    self.assertEqual(app.composer.text, "")

    async def test_background_sync_project_info_and_live_ui_updates(self) -> None:
        from unittest.mock import AsyncMock, patch

        from webaiprovider import ModelRef

        from tui.commands.completer import build_slash_picker

        async def _drain_bg_tasks(target_app: SiopeApp) -> None:
            for _ in range(20):
                pending = tuple(t for t in target_app._bg_tasks if not t.done())
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                await asyncio.sleep(0)
                if not target_app._bg_tasks:
                    break

        os.environ["SIOPECHAT_NO_BROWSER"] = "1"
        registry = FakeProviderRegistry(stream_delay=0.005)
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT,
                    {"session": "tok1"},
                    label="syncer",
                )
                prov = await backend.accounts.provider_for(acc.key)
                remote_proj = await prov.projects.create(
                    "Remote Workspace", instruction="Keep answers concise."
                )
                await remote_proj.attachments.create(b"spec body", name="brief.txt")
                remote_proj_chat = await prov.chats.create("Proj Thread", project=remote_proj)
                op = await remote_proj_chat.responses.create("hello inside project")
                await op.wait()

                app = SiopeApp(backend)
                async with app.run_test(size=(130, 40)) as pilot:
                    # Wait for non-blocking startup sync_all and its event callbacks to settle
                    for _ in range(60):
                        if (
                            not app._bg_tasks
                            and app.completion_cache.get_projects_cached(acc.key)
                            and app.completion_cache.get_chats_cached(acc.key)
                        ):
                            break
                        await asyncio.sleep(0.02)
                    await _drain_bg_tasks(app)
                    await pilot.pause()

                    cached_projs = app.completion_cache.get_projects_cached(acc.key)
                    cached_chats = app.completion_cache.get_chats_cached(acc.key)
                    self.assertEqual([p.name for p in cached_projs], ["Remote Workspace"])
                    self.assertEqual([c.title for c in cached_chats], ["Proj Thread"])

                    # /project-list & /project-info render /help-style cards from synced metadata
                    await execute_command(app, "/project-list")
                    plist = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(plist)
                    assert plist is not None
                    self.assertEqual(plist.title, "Projects")
                    self.assertEqual(plist.kind, "help")
                    self.assertIn("Remote Workspace", plist.body)
                    self.assertIn("1 chat(s)", plist.body)

                    await execute_command(app, '/project-info "Remote Workspace"')
                    pinfo = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(pinfo)
                    assert pinfo is not None
                    self.assertEqual(pinfo.kind, "help")
                    self.assertIn("Keep answers concise.", pinfo.body)
                    self.assertIn("brief.txt", pinfo.body)
                    self.assertIn("Proj Thread", pinfo.body)

                    # In-memory /chat-open and /project-info completions include project details
                    chat_ac = await build_slash_picker(app, "/chat-open ", len("/chat-open "))
                    self.assertIsNotNone(chat_ac)
                    assert chat_ac is not None
                    self.assertTrue(
                        any(
                            o.label == "Proj Thread" and "Remote Workspace" in o.detail
                            for o in chat_ac.items
                        )
                    )
                    proj_ac = await build_slash_picker(app, "/project-info ", len("/project-info "))
                    self.assertIsNotNone(proj_ac)
                    assert proj_ac is not None
                    self.assertTrue(any(o.label == "Remote Workspace" for o in proj_ac.items))

                    # /project-chat-list & 2-step /project-chat-open <project> <chat>
                    await execute_command(app, '/project-chat-list "Remote Workspace"')
                    pcl_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(pcl_card)
                    assert pcl_card is not None
                    self.assertEqual(pcl_card.kind, "help")
                    self.assertIn("Proj Thread", pcl_card.body)

                    pco_p = await build_slash_picker(
                        app, "/project-chat-open ", len("/project-chat-open ")
                    )
                    self.assertIsNotNone(pco_p)
                    assert pco_p is not None
                    self.assertTrue(any(o.label == "Remote Workspace" for o in pco_p.items))

                    pco_c_cmd = '/project-chat-open "Remote Workspace" '
                    pco_c = await build_slash_picker(app, pco_c_cmd, len(pco_c_cmd))
                    self.assertIsNotNone(pco_c)
                    assert pco_c is not None
                    self.assertEqual([o.label for o in pco_c.items], ["Proj Thread"])

                    await execute_command(
                        app, '/project-chat-open "Remote Workspace" "Proj Thread"'
                    )
                    await pilot.pause()
                    self.assertIsNotNone(app.workspace.focused.chat_id)
                    self.assertEqual(app.workspace.focused.project_name, "Remote Workspace")

                    # /project-chat-list & 2-step /project-chat-open <project> <chat>
                    await execute_command(app, '/project-chat-list "Remote Workspace"')
                    pcl_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(pcl_card)
                    assert pcl_card is not None
                    self.assertEqual(pcl_card.kind, "help")
                    self.assertIn("Proj Thread", pcl_card.body)

                    pco_p = await build_slash_picker(
                        app, "/project-chat-open ", len("/project-chat-open ")
                    )
                    self.assertIsNotNone(pco_p)
                    assert pco_p is not None
                    self.assertTrue(any(o.label == "Remote Workspace" for o in pco_p.items))

                    pco_c_cmd = '/project-chat-open "Remote Workspace" '
                    pco_c = await build_slash_picker(app, pco_c_cmd, len(pco_c_cmd))
                    self.assertIsNotNone(pco_c)
                    assert pco_c is not None
                    self.assertEqual([o.label for o in pco_c.items], ["Proj Thread"])

                    await execute_command(
                        app, '/project-chat-open "Remote Workspace" "Proj Thread"'
                    )
                    await pilot.pause()
                    self.assertIsNotNone(app.workspace.focused.chat_id)
                    self.assertEqual(app.workspace.focused.project_name, "Remote Workspace")

                    # Ensure any pending background tasks/events have settled before asserting
                    await _drain_bg_tasks(app)
                    await pilot.pause()

                    # An unchanged sync leaves the completion catalog populated.
                    with (
                        patch.object(
                            backend.models, "list", AsyncMock(wraps=backend.models.list)
                        ) as read_models,
                        patch.object(
                            backend.projects, "list", AsyncMock(wraps=backend.projects.list)
                        ) as read_projects,
                        patch.object(
                            backend.chats, "list", AsyncMock(wraps=backend.chats.list)
                        ) as read_chats,
                    ):
                        await app.run_background_sync(account_key=acc.key)
                    for read in (read_models, read_projects, read_chats):
                        read.assert_not_awaited()

                    # Live refresh of open /model picker when background sync sees a new model
                    await execute_command(app, "/model")
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    self.assertEqual(app.picker.model.mode, "model")
                    prov.models._models.append(
                        ModelRef(provider=acc.provider, id="gpt-5-pro", name="GPT-5 Pro")
                    )
                    await app.run_background_sync(account_key=acc.key, notify=False)
                    await pilot.pause()
                    self.assertIsNotNone(app.picker.model)
                    assert app.picker.model is not None
                    self.assertIn(f"{acc.key}:gpt-5-pro", {o.id for o in app.picker.model.items})
                    app.picker.show_model(None)

                    # Live refresh of open Projects card via non-blocking /sync
                    await execute_command(app, "/project-list")
                    await prov.projects.create("Added Project", instruction="Extra rules")
                    await execute_command(app, "/sync")
                    if app._sync_bg_task is not None:
                        await app._sync_bg_task
                    await pilot.pause()
                    updated_card = app.workspace.focused.ephemeral_card
                    self.assertIsNotNone(updated_card)
                    assert updated_card is not None
                    self.assertIn("Added Project", updated_card.body)

                    # Open synced chat and live-sync remote title + new message without blocking
                    await execute_command(app, "/chat-open Proj Thread")
                    if task := app.workspace.focused.loading_task:
                        await task
                    await _drain_bg_tasks(app)
                    await pilot.pause()
                    pane = app.workspace.focused
                    self.assertIsNotNone(pane.chat_id)
                    assert pane.chat_id is not None
                    self.assertTrue(any("hello inside project" in m.text for m in pane.messages))

                    await remote_proj_chat.rename("Proj Thread Renamed")
                    op2 = await remote_proj_chat.responses.create("later remote turn")
                    await op2.wait()
                    self.assertTrue(await backend.chats.sync_chat(pane.chat_id))
                    await _drain_bg_tasks(app)
                    await pilot.pause()
                    self.assertEqual(pane.chat_title, "Proj Thread Renamed")
                    self.assertTrue(any("later remote turn" in m.text for m in pane.messages))

                    # Cross-account /chat-open & /project-chat-open list all accounts regardless of active model,
                    # and opening a chat sets pane model/effort from last response or provider default.
                    acc2 = await backend.accounts.add_from_cookies(
                        WebAIProviderType.CLAUDE,
                        {"session": "tok2"},
                        label="work",
                    )
                    await backend.accounts.set_preferences(
                        acc2.key, default_model="claude-sonnet-4", default_effort="high"
                    )
                    app.completion_cache.invalidate()
                    empty_claude_chat = await backend.chats.create(acc2.key, title="Empty Claude")
                    resp_chat = await backend.chats.create(acc.key, title="Modelled Chat")
                    async for _ in backend.messages.send(
                        resp_chat.id, "hi", model="gpt-5-mini", effort="low"
                    ):
                        pass

                    # Switch active pane to Claude account first
                    await execute_command(app, "/chat-new")
                    app.workspace.focused.account_key = acc2.key
                    app.workspace.focused.provider = acc2.provider
                    app.workspace.focused.model = "claude-sonnet-4"
                    await pilot.pause()
                    self.assertEqual(app.workspace.focused.account_key, acc2.key)

                    # Even with Claude active, /chat-open and /project-chat-open list ChatGPT chats & projects
                    cross_chats = await build_slash_picker(app, "/chat-open ", len("/chat-open "))
                    self.assertIsNotNone(cross_chats)
                    assert cross_chats is not None
                    self.assertIn("-np", cross_chats.title)
                    self.assertIn("-p:", cross_chats.title)
                    self.assertIn("-wp:", cross_chats.title)
                    self.assertIn("-a:", cross_chats.title)
                    self.assertTrue(any(o.label == "Modelled Chat" for o in cross_chats.items))
                    cross_projs = await build_slash_picker(
                        app, "/project-chat-open ", len("/project-chat-open ")
                    )
                    self.assertIsNotNone(cross_projs)
                    assert cross_projs is not None
                    self.assertIn("-wp:", cross_projs.title)
                    self.assertIn("-a:", cross_projs.title)
                    self.assertTrue(any(o.label == "Remote Workspace" for o in cross_projs.items))

                    # -np, -p:<project>, -wp:<provider>, -a:<account> work in ANY order (before or after query)
                    np_chats = await build_slash_picker(
                        app, "/chat-open -np ", len("/chat-open -np ")
                    )
                    assert np_chats is not None
                    np_labels = {o.label for o in np_chats.items}
                    self.assertIn("Modelled Chat", np_labels)
                    self.assertIn("Empty Claude", np_labels)
                    self.assertNotIn("Proj Thread", np_labels)

                    # Flags before AND after query text + mid-typing partial flag preserve picker items
                    before_q = await build_slash_picker(
                        app, "/chat-open -np Modelled", len("/chat-open -np Modelled")
                    )
                    after_q = await build_slash_picker(
                        app, "/chat-open Modelled -np", len("/chat-open Modelled -np")
                    )
                    partial_flag = await build_slash_picker(
                        app, "/chat-open Modelled -n", len("/chat-open Modelled -n")
                    )
                    assert before_q is not None and after_q is not None and partial_flag is not None
                    self.assertEqual([o.label for o in before_q.items], ["Modelled Chat"])
                    self.assertEqual([o.label for o in after_q.items], ["Modelled Chat"])
                    self.assertEqual([o.label for o in partial_flag.items], ["Modelled Chat"])

                    proj_filtered = await build_slash_picker(
                        app, "/chat-open -p:Remote", len("/chat-open -p:Remote")
                    )
                    assert proj_filtered is not None
                    self.assertEqual(
                        [o.label for o in proj_filtered.items], ["Proj Thread Renamed"]
                    )

                    claude_chats = await build_slash_picker(
                        app, "/chat-open -wp:claude ", len("/chat-open -wp:claude ")
                    )
                    assert claude_chats is not None
                    self.assertEqual([o.label for o in claude_chats.items], ["Empty Claude"])

                    acc_chats = await build_slash_picker(
                        app, "/chat-open -a:claude ", len("/chat-open -a:claude ")
                    )
                    assert acc_chats is not None
                    self.assertEqual([o.label for o in acc_chats.items], ["Empty Claude"])

                    filtered_gpt = await build_slash_picker(
                        app,
                        "/chat-open -np -wp:chatgpt Modelled",
                        len("/chat-open -np -wp:chatgpt Modelled"),
                    )
                    assert filtered_gpt is not None
                    self.assertEqual([o.label for o in filtered_gpt.items], ["Modelled Chat"])

                    pco_claude = await build_slash_picker(
                        app,
                        "/project-chat-open -wp:claude ",
                        len("/project-chat-open -wp:claude "),
                    )
                    self.assertIsNone(pco_claude)
                    pco_gpt = await build_slash_picker(
                        app,
                        "/project-chat-open -wp:chatgpt ",
                        len("/project-chat-open -wp:chatgpt "),
                    )
                    assert pco_gpt is not None
                    self.assertTrue(any(o.label == "Remote Workspace" for o in pco_gpt.items))

                    from tui.commands.completer.core import should_auto_execute_arg_payload
                    from tui.commands.registry import COMMAND_BY_NAME

                    self.assertNotIn("settings", COMMAND_BY_NAME)
                    self.assertNotIn("general", COMMAND_BY_NAME)
                    self.assertIn("-wp:claude", claude_chats.items[0].payload)
                    self.assertIn("-np -wp:chatgpt", filtered_gpt.items[0].payload)
                    self.assertIn("-wp:chatgpt", pco_gpt.items[0].payload)
                    self.assertFalse(
                        should_auto_execute_arg_payload(
                            "/project-chat-open -wp:chatgpt `Remote Workspace`"
                        )
                    )
                    self.assertTrue(
                        should_auto_execute_arg_payload(
                            "/project-chat-open -wp:chatgpt `Remote Workspace` `Proj Thread`"
                        )
                    )
                    self.assertFalse(should_auto_execute_arg_payload("/chat-open -np -wp:chatgpt"))
                    self.assertTrue(
                        should_auto_execute_arg_payload(
                            "/chat-open -np -wp:chatgpt `Modelled Chat`"
                        )
                    )

                    # Opening chat with response selects response's model/effort
                    await execute_command(app, '/chat-open "Modelled Chat"')
                    if task := app.workspace.focused.loading_task:
                        await task
                    await pilot.pause()
                    self.assertEqual(app.workspace.focused.model, "gpt-5-mini")
                    self.assertEqual(app.workspace.focused.effort, "low")

                    # Opening empty chat selects provider account default model/effort
                    await execute_command(app, f"/chat-open {empty_claude_chat.id}")
                    if task := app.workspace.focused.loading_task:
                        await task
                    await pilot.pause()
                    self.assertEqual(app.workspace.focused.model, "claude-sonnet-4")
                    self.assertEqual(app.workspace.focused.effort, "high")

                    # Switching themes clears previous composer TextArea bgcolor and emits no redundant toast
                    app.status_bar.set_toast("")
                    await execute_command(app, "/theme amethyst-obsidian")
                    await pilot.pause()
                    self.assertEqual(app.composer.theme, "siopechat_live_amethyst-obsidian")
                    self.assertIsNotNone(app.composer._theme.base_style.bgcolor)
                    await execute_command(app, "/theme amethyst")
                    await pilot.pause()
                    self.assertEqual(app.composer.theme, "siopechat_live_amethyst")
                    bg_col = app.composer._theme.base_style.bgcolor
                    self.assertTrue(bg_col is None or bg_col.name == "default")
                    bg_rule = app.composer.styles.get_rule("background")
                    self.assertTrue(bg_rule is None or getattr(bg_rule, "ansi", None) == -1)
                    self.assertEqual(app.status_bar._toast, "")

    async def test_send_while_streaming_and_edit_unanswered_turn_escape(self) -> None:
        from siopechat_backend import MessageRecord

        os.environ["SIOPECHAT_NO_BROWSER"] = "1"
        registry = FakeProviderRegistry(stream_delay=0.12)
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT,
                    {"session": "tok1"},
                    label="Work",
                )
                app = SiopeApp(backend=backend)
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause(0.1)
                    pane = app.workspace.focused
                    # 1. Send first prompt and immediately send second while still streaming
                    app.composer.load_text("First slow prompt")
                    await pilot.press("enter")
                    await pilot.pause(0.02)
                    self.assertTrue(pane.streaming)

                    app.composer.load_text("Second prompt interrupts")
                    await pilot.press("enter")
                    for _ in range(60):
                        if not pane.streaming and any(
                            m.role == "assistant" and "Second prompt interrupts" in m.text
                            for m in pane.messages
                        ):
                            break
                        await pilot.pause(0.05)
                    self.assertFalse(pane.streaming)
                    self.assertTrue(
                        any(
                            m.role == "assistant" and "Second prompt interrupts" in m.text
                            for m in pane.messages
                        )
                    )
                    self.assertEqual(
                        [prompt.text for prompt, _ in pane.turns() if prompt is not None],
                        ["First slow prompt", "Second prompt interrupts"],
                    )

                    # 2. Unanswered user turn edit mode must cancel on Esc and submit cleanly
                    pane.messages.append(
                        MessageRecord("u_orphan", pane.chat_id or "", 99, "user", "Orphan prompt")
                    )
                    orphan_idx = len(pane.turns()) - 1
                    pane.selected_turn_index = orphan_idx
                    await execute_command(app, "/edit")
                    await pilot.pause(0.05)
                    self.assertEqual(pane.editing_turn_index, orphan_idx)
                    self.assertIsNone(pane.editing_ai_msg_id)
                    await pilot.press("escape")
                    await pilot.pause(0.05)
                    self.assertIsNone(pane.editing_turn_index)

                    pane.selected_turn_index = orphan_idx
                    await execute_command(app, "/edit")
                    await pilot.pause(0.05)
                    app.composer.load_text("Edited orphan prompt")
                    await pilot.press("enter")
                    for _ in range(60):
                        if not pane.streaming and any(
                            m.role == "assistant" and "Edited orphan prompt" in m.text
                            for m in pane.messages
                        ):
                            break
                        await pilot.pause(0.05)
                    self.assertIsNone(pane.editing_turn_index)
                    self.assertFalse(pane.streaming)
                    self.assertTrue(
                        any(
                            m.role == "assistant" and "Edited orphan prompt" in m.text
                            for m in pane.messages
                        )
                    )

    async def test_project_chat_new_creates_named_project_chat_on_first_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=FakeProviderRegistry()) as backend:
                acc = await backend.accounts.add_from_cookies(
                    WebAIProviderType.CHATGPT, {"session": "tok1"}, label="work"
                )
                proj = await backend.projects.create(acc.key, "WorkProj")
                app = SiopeApp(backend=backend)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause(0.1)
                    before_count = len((await backend.chats.list(acc.key)).items)
                    await execute_command(app, "/project-chat-new WorkProj")
                    await pilot.pause(0.1)
                    pane = app.workspace.focused
                    self.assertEqual(pane.project_id, proj.id)
                    self.assertEqual(pane.project_name, "WorkProj")
                    # Do not pre-persist an empty "New Chat" row before first send
                    self.assertIsNone(pane.chat_id)
                    self.assertEqual(len((await backend.chats.list(acc.key)).items), before_count)

                    app.composer.load_text("Project architecture question")
                    await pilot.press("enter")
                    for _ in range(60):
                        if not pane.streaming and any(m.role == "assistant" for m in pane.messages):
                            break
                        await pilot.pause(0.05)

                    self.assertIsNotNone(pane.chat_id)
                    assert pane.chat_id is not None
                    self.assertEqual(pane.project_id, proj.id)
                    self.assertEqual(pane.project_name, "WorkProj")
                    self.assertEqual(pane.chat_title, "Project architecture question")
                    summary = await backend.chats.get_summary(pane.chat_id)
                    self.assertEqual(summary.project_id, proj.id)
                    self.assertEqual(summary.title, "Project architecture question")


if __name__ == "__main__":
    unittest.main()
