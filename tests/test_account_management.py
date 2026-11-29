"""Local account lifecycle and selection without remote mutations."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from settings import Settings
from tests.account_fixture import configured_application as create_application
from tests.async_support import run_sync
from tests.tui_support import immediate, terminal


class EmptyAccountStartupTests(unittest.TestCase):
    def test_new_install_is_empty_and_first_account_is_selected(self):
        from bootstrap import create_application

        with tempfile.TemporaryDirectory() as folder:
            api = create_application(Path(folder))
            try:
                accounts = api.get("accounts")
                self.assertEqual(accounts.items(), [])
                self.assertEqual(accounts.active_accounts(), [])
                self.assertEqual(accounts.active(), "")
                with terminal(account_service=accounts) as (view, _):
                    view._read_in_background = immediate
                    view.settings_dialog.open("accounts")
                    self.assertEqual(view.session_dialog.render_accounts(), [])
                    view.session_dialog.remove()
                    view.edit_account()
                    view.new_tab()
                    view.input.text = "Hello"
                    view.submit_prompt()
                    self.assertTrue(any(tab.get("draft") == "Hello" for tab in view.tabs))
                    self.assertEqual(view.tab_kind, "settings")
                    key = accounts.add("gemini", "Personal")
                    self.assertEqual(accounts.active(), key)
                    self.assertEqual(len(accounts.items()), 1)
                    self.assertTrue(view.select_account(key))
                    self.assertEqual(view.account_key, key)
                self.assertEqual(
                    Settings(api.settings.path).snapshot()["accounts"]["items"][0]["label"],
                    "Personal",
                )
            finally:
                run_sync(api.runtime.aclose)


class AccountManagementTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.api = create_application(Path(self.folder.name))
        self.addCleanup(run_sync, self.api.runtime.aclose)
        self.accounts = self.api.get("accounts")
        self.gemini = self.accounts.add("gemini", "Gemini personal")

    def verify_account(self, key):
        self.accounts.credentials(key).save({"session": "verified test session"})
        self.accounts._remember_verification(key)

    def test_legacy_account_settings_default_to_enabled(self):
        data = self.api.settings.snapshot()
        data["accounts"]["items"][-1].pop("enabled")
        self.api.settings.path.write_text(json.dumps(data), encoding="utf-8")

        reloaded = Settings(self.api.settings.path)

        self.assertTrue(reloaded.snapshot()["accounts"]["items"][-1]["enabled"])

    def test_logout_preserves_archive_and_hides_it_until_reverification(self):
        from webaiprovider import Capability
        from webaiprovider.accounts.status import SessionState, SessionStatus

        archive = self.api.get("archive")
        chat_page = {
            "items": [{"id": f"@{self.gemini}/chat", "title": "Saved chat"}],
            "cursor": None,
        }
        project_page = {
            "items": [{"id": f"@{self.gemini}/project", "name": "Saved project"}],
            "cursor": None,
        }
        archive.put(self.gemini, "chats", "", chat_page)
        archive.put(self.gemini, "containers", "", project_page)
        archive.put(self.gemini, "conversation", "chat", {"title": "Saved chat", "messages": []})
        self.accounts.repository.put(
            self.gemini, "catalog", {"account_key": self.gemini, "catalog": {"models": []}}
        )
        self.verify_account(self.gemini)
        self.accounts._providers[self.gemini] = Mock(
            capabilities=frozenset({Capability.PROJECTS}),
            opened=True,
            forget_session=AsyncMock(
                return_value=SessionStatus(SessionState.LOGIN_REQUIRED, False)
            ),
            close=AsyncMock(),
            transport=Mock(authenticated=True),
        )

        def cached_read(key, kind, remote, _fetch, *_args, **_kwargs):
            return archive.get(key, kind, remote or "")

        with patch.object(self.accounts, "read_record", side_effect=cached_read):
            self.assertEqual(
                run_sync(self.accounts.list_chats(account_keys={self.gemini}))["items"],
                chat_page["items"],
            )
            self.assertEqual(
                run_sync(self.accounts.all_projects(account_keys={self.gemini}))["items"],
                project_page["items"],
            )

        run_sync(self.accounts.session_action(self.gemini, "logout"))

        self.assertFalse(self.accounts.status(self.gemini)["authenticated"])
        self.assertEqual(archive.get(self.gemini, "chats", ""), chat_page)
        self.assertEqual(archive.get(self.gemini, "containers", ""), project_page)
        self.assertEqual(archive.get(self.gemini, "conversation", "chat")["title"], "Saved chat")
        self.assertIsNotNone(self.accounts.repository.get(self.gemini, "catalog"))
        self.assertTrue(
            self.accounts.repository.get(self.gemini, "verification")["requires_verification"]
        )
        self.assertIsNone(self.accounts.cached(self.gemini, "chat"))
        with self.assertRaisesRegex(ValueError, "yeniden doğrulanmalı"):
            run_sync(self.accounts.load, "chat", self.gemini)
        with terminal(account_service=self.accounts) as (view, _):
            view.restore_session(
                {
                    "tabs": [
                        {
                            "tab_id": "logged-out-tab",
                            "account_key": self.gemini,
                            "conversation_id": f"@{self.gemini}/chat",
                        }
                    ]
                }
            )
            self.assertNotEqual(view.tabs[view.active_tab]["tab_id"], "logged-out-tab")
            self.assertIsNone(view.tabs[view.active_tab]["conversation_id"])
        with patch.object(self.accounts, "read_record", side_effect=cached_read):
            self.assertEqual(
                run_sync(self.accounts.list_chats(account_keys={self.gemini}))["items"], []
            )
            self.assertEqual(
                run_sync(self.accounts.all_projects(account_keys={self.gemini}))["items"], []
            )

        self.accounts._remember_verification(self.gemini)
        with patch.object(self.accounts, "read_record", side_effect=cached_read):
            self.assertEqual(
                run_sync(self.accounts.list_chats(account_keys={self.gemini}))["items"],
                chat_page["items"],
            )
            self.assertEqual(
                run_sync(self.accounts.all_projects(account_keys={self.gemini}))["items"],
                project_page["items"],
            )

    def test_account_can_be_disabled_and_reenabled_without_losing_archive_data(self):
        archive = self.api.get("archive")
        chat_page = {
            "items": [{"id": f"@{self.gemini}/chat", "title": "Saved chat"}],
            "cursor": None,
        }
        archive.put(self.gemini, "chats", "", chat_page)
        self.verify_account(self.gemini)
        self.accounts.select(self.gemini)

        def cached_read(key, kind, remote, _fetch, *_args, **_kwargs):
            return archive.get(key, kind, remote or "")

        with terminal(account_service=self.accounts) as (view, _):
            view._read_in_background = immediate
            view.refresh_sidebar = Mock()
            view.refresh_provider_catalog = Mock()
            view.select_account(self.gemini)
            view.session_dialog.activate(focus=False)
            view.session_dialog.action_layout()
            view.session_dialog.buttons["toggle_enabled"].handler()

            self.assertFalse(self.accounts.item(self.gemini)["account_enabled"])
            self.assertTrue(self.accounts.status(self.gemini)["authenticated"])
            self.assertNotIn(self.gemini, {item["key"] for item in self.accounts.active_accounts()})
            self.assertEqual(
                self.api.settings.snapshot()["accounts"]["selected"]["gemini"], self.gemini
            )
            self.assertEqual(archive.get(self.gemini, "chats", ""), chat_page)
            with patch.object(self.accounts, "read_record", side_effect=cached_read):
                self.assertEqual(
                    run_sync(self.accounts.list_chats(account_keys={self.gemini}))["items"], []
                )
            self.assertIn("devre dışı", view.session_dialog.render_state().casefold())

            view.session_dialog.action_layout()
            view.session_dialog.buttons["toggle_enabled"].handler()

        self.assertTrue(self.accounts.item(self.gemini)["account_enabled"])
        with patch.object(self.accounts, "read_record", side_effect=cached_read):
            self.assertEqual(
                run_sync(self.accounts.list_chats(account_keys={self.gemini}))["items"],
                chat_page["items"],
            )

    def test_rename_preserves_identity_credentials_and_preferences(self):
        key = self.gemini
        self.accounts.select(key)
        self.accounts.remember(key, "model", "effort")
        path = self.accounts.credentials(key)
        path.save({"session": "preserved session"})
        before = self.api.settings.snapshot()["accounts"]
        renamed = self.accounts.rename(key, "  Work account  ")
        self.assertEqual(renamed["label"], "Work account")
        self.assertEqual(renamed["key"], key)
        self.assertEqual(path.load(), {"session": "preserved session"})
        after = Settings(self.api.settings.path).snapshot()["accounts"]
        self.assertEqual(after["active"], before["active"])
        self.assertEqual(after["selected"], before["selected"])
        self.assertEqual(after["preferences"], before["preferences"])
        item = next(x for x in after["items"] if x["provider"] + "/" + x["id"] == key)
        self.assertEqual(item["label"], "Work account")
        for invalid in ("", "   ", "x" * 81):
            with self.assertRaises(ValueError):
                self.accounts.rename(key, invalid)
        self.assertEqual(self.accounts.item(key)["label"], "Work account")
        with self.assertRaises(ValueError):
            self.accounts.rename("gemini/missing", "Missing")

    def test_edit_button_opens_selected_account_name_form(self):
        with terminal(account_service=self.accounts) as (view, _):
            view._read_in_background = immediate
            view.refresh_sidebar = Mock()
            view.refresh_provider_catalog = Mock()
            view.select_account(self.gemini)
            view.settings_dialog.open("accounts")
            view.forms.open = Mock()
            view.session_dialog.edit_account_button.handler()
            _, fields, submit = view.forms.open.call_args.args
            self.assertEqual(fields[0][0], "label")
            self.assertEqual(fields[0][2], "Gemini personal")
            submit({"label": "Gemini work"})
            self.assertEqual(self.accounts.item(self.gemini)["label"], "Gemini work")
            self.assertEqual(view.session_state["account"], "Gemini work")
            self.assertIn("Gemini work", view.session_dialog.render_accounts()[1][1])

    def test_remove_account_clears_credentials_preferences_and_selection_on_restart(self):
        key = self.gemini
        self.accounts.select(key)
        self.accounts.remember(key, "model", "effort")
        path = self.accounts.credentials(key)
        path.save({"__Secure-1PSID": "test"})
        keep = self.accounts.directory(key) / "history-to-keep.txt"
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text("local history")
        self.accounts._remember_verification(key)
        run_sync(self.accounts.remove(key))
        self.assertFalse(path.exists())
        self.assertTrue(keep.exists())
        data = Settings(self.api.settings.path).snapshot()["accounts"]
        self.assertNotIn(key, [x["provider"] + "/" + x["id"] for x in data["items"]])
        self.assertNotIn(key, data["selected"].values())
        self.assertNotIn(key, data["preferences"])
        self.assertEqual(self.accounts.active(), "chatgpt/default")

    def test_settings_write_failure_keeps_account_credentials_and_database_records(self):
        path = self.accounts.credentials(self.gemini)
        path.save({"__Secure-1PSID": "retained"})
        with (
            patch.object(
                self.accounts.repository, "delete", wraps=self.accounts.repository.delete
            ) as delete,
            patch.object(self.accounts.settings, "_commit", side_effect=OSError("disk full")),
        ):
            with self.assertRaisesRegex(OSError, "disk full"):
                run_sync(self.accounts.remove(self.gemini))

        delete.assert_not_called()
        self.assertIn(self.gemini, [item["key"] for item in self.accounts.items()])
        self.assertEqual(path.load(), {"__Secure-1PSID": "retained"})

    def test_database_delete_failure_restores_account_settings(self):
        before = self.accounts.settings.snapshot()["accounts"]
        with patch.object(self.accounts.repository, "delete", side_effect=OSError("db locked")):
            with self.assertRaisesRegex(OSError, "db locked"):
                run_sync(self.accounts.remove(self.gemini))

        self.assertEqual(self.accounts.settings.snapshot()["accounts"], before)
        self.assertIn(self.gemini, [item["key"] for item in self.accounts.items()])

    def test_last_enabled_account_and_busy_account_are_not_removed(self):
        self.accounts._sending[self.gemini] = 1
        with self.assertRaises(RuntimeError):
            run_sync(self.accounts.remove(self.gemini))
        self.accounts._sending[self.gemini] = 0
        run_sync(self.accounts.remove(self.gemini))
        with self.assertRaisesRegex(ValueError, "Son etkin hesap"):
            run_sync(self.accounts.remove("chatgpt/default"))
        self.assertEqual(len(self.accounts.items()), 1)

    def test_account_click_updates_index_focus_and_target_for_profile_actions(self):
        with terminal(account_service=self.accounts) as (view, _):
            view._read_in_background = immediate
            view.refresh_sidebar = Mock()
            view.refresh_provider_catalog = Mock()
            view.settings_dialog.open("accounts")
            from prompt_toolkit.data_structures import Point
            from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

            view.session_dialog.render_accounts()[1][2](
                MouseEvent(Point(0, 1), MouseEventType.MOUSE_UP, MouseButton.LEFT, frozenset())
            )
            self.assertEqual(view.account_key, self.gemini)
            self.assertEqual(view.session_dialog.account_index, 1)
            self.assertIs(view.app.layout.current_control, view.session_dialog.account_control)
            self.assertTrue(view.session_dialog.render_accounts()[1][1].startswith("› "))
            self.assertIn("Gemini personal", view.session_state["account"])

    def test_delete_confirmation_removes_local_account_tabs_and_selects_fallback(self):
        with terminal(account_service=self.accounts) as (view, _):
            view._read_in_background = immediate
            view.refresh_sidebar = Mock()
            view.refresh_provider_catalog = Mock()
            view.provider_filter = {"chatgpt"}
            view.account_filter = {"chatgpt/default"}
            view.settings_dialog.open("accounts")
            view.session_dialog.remove()
            self.assertTrue(view.forms.visible)
            self.assertEqual(len(self.accounts.items()), 2)
            view.forms.confirm_buttons[0].handler()
            self.assertEqual([x["key"] for x in self.accounts.items()], [self.gemini])
            self.assertEqual(view.account_key, self.gemini)
            self.assertIsNone(view.provider_filter)
            self.assertIsNone(view.account_filter)
            self.assertTrue(all(x.get("account_key") != "chatgpt/default" for x in view.tabs))
            self.assertIn("silindi", view.session_dialog.message)
