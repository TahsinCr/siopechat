"""Account-scoped library browsing and stable native-date sorting."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from webaiprovider.collections import Page
from webaiprovider.providers.gemini.history import parse_chat_page
from webaiprovider.providers.gemini.notebooks import project_from_native
from webaiprovider.resources.chat.types import Conversation

from tests.account_fixture import configured_application as create_application
from tests.async_support import run_sync
from tests.fakes import Accounts
from tests.provider_fakes import notebook
from tests.tui_support import terminal
from tui.library import modified_time, sort_records


class LibraryTests(unittest.TestCase):
    def test_all_sort_directions_keep_missing_dates_last(self):
        rows = [
            {
                "id": "b",
                "title": "Beta",
                "metadata": {"native": {"updated_at": "2026-10-10T00:00:00Z"}},
            },
            {"id": "a", "name": "Alpha", "update_time": 100},
            {"id": "c", "title": "Zulu"},
        ]
        for mode, expected in [
            ("time_desc", "bac"),
            ("time_asc", "abc"),
            ("name_asc", "abc"),
            ("name_desc", "cba"),
        ]:
            self.assertEqual("".join(x["id"] for x in sort_records(rows, mode)), expected)
        self.assertEqual([x["id"] for x in rows], list("bac"))

    def test_time_sort_extracts_each_date_once_and_keeps_stable_ties(self):
        rows = [
            {"id": "c", "title": "Zulu", "updated_at": "2026-10-10T00:00:00Z"},
            {"id": "a", "title": "Alpha", "updated_at": "2026-10-10T00:00:00Z"},
            {"id": "b", "title": "Beta", "updated_at": "2026-10-10T00:00:00Z"},
            {"id": "u", "title": "Missing"},
        ]
        with patch("tui.library.modified_time", wraps=modified_time) as read_time:
            self.assertEqual(
                [row["id"] for row in sort_records(rows, "time_desc")], ["a", "b", "c", "u"]
            )
        self.assertEqual(read_time.call_count, len(rows))

    def test_gemini_native_dates_are_normalized_for_both_record_types(self):
        chat = parse_chat_page(
            [[None, None, [["c_x", "Title", None, None, None, [100, 500000000]]]]]
        )[0]
        self.assertEqual(chat.metadata["updated_at"], 100.5)
        row = notebook()
        row[1][14] = [None, [200, 250000000]]
        self.assertEqual(project_from_native(row, "a").metadata["updated_at"], 200.25)

    def test_sidebar_filters_projects_and_chats_by_account_and_excludes_disabled_providers(self):
        service = Accounts()
        with terminal(account_service=service) as (view, _):
            view.sidebar_collapsed = set()
            view.sidebar_items = [
                {"id": "@chatgpt/default/c", "title": "GPT", "provider_id": "chatgpt"},
                {"id": "@gemini/personal/c", "title": "Gemini", "provider_id": "gemini"},
            ]
            view.project_items = {
                "@chatgpt/default/p": {"name": "GPT project", "provider_id": "chatgpt"},
                "@gemini/personal/p": {"name": "Gemini project", "provider_id": "gemini"},
            }
            view.account_filter = {"gemini/personal"}
            view._build_sidebar_rows()
            self.assertEqual(
                [x["title"] for x in view.sidebar_rows if x["kind"] == "project"],
                ["Gemini project"],
            )
            self.assertEqual(
                [x["title"] for x in view.sidebar_rows if x["kind"] == "chat"], ["Gemini"]
            )
            view.account_filter = None
            service.entries[1]["enabled"] = False
            view._build_sidebar_rows()
            self.assertEqual(
                [x["title"] for x in view.sidebar_rows if x["kind"] == "project"], ["GPT project"]
            )
            self.assertEqual(
                [x["title"] for x in view.sidebar_rows if x["kind"] == "chat"], ["GPT"]
            )

    def test_library_can_browse_inactive_account_without_changing_sender(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_application(Path(directory))
            try:
                accounts = app.get("accounts")
                second = accounts.add("chatgpt", "Second")
                accounts.status = lambda _: {"saved_snapshot": True}
                accounts.browser_connected = lambda _: True
                for key in ("chatgpt/default", second):
                    provider = accounts.provider(key)
                    provider._opened = True
                    provider._list_chats_data = AsyncMock(
                        return_value=Page((Conversation("c", key),))
                    )
                before = accounts.active()
                page = run_sync(accounts.list_chats(account_keys={second}))
                self.assertEqual(len(page["items"]), 1)
                self.assertEqual(page["items"][0]["account_id"], second.split("/")[1])
                self.assertEqual(accounts.active(), before)
                accounts._providers["chatgpt/default"]._list_chats_data.assert_not_called()
            finally:
                run_sync(app.runtime.aclose)

    def test_busy_chat_with_raw_or_canonical_id_does_not_duplicate_sidebar_rows(self):
        service = Accounts()
        with terminal(account_service=service) as (view, _):
            view.sidebar_collapsed = set()
            view.account_key = "gemini/personal"
            view.sidebar_items = [
                {
                    "id": "@gemini/personal/c_123",
                    "title": "Test Chat",
                    "provider_id": "gemini",
                }
            ]
            view.tabs = [
                {
                    "conversation_id": "c_123",
                    "title": "Test Chat",
                    "account_key": "gemini/personal",
                    "busy": True,
                }
            ]
            view._build_sidebar_rows()
            chat_rows = [x for x in view.sidebar_rows if x["kind"] == "chat"]
            self.assertEqual(len(chat_rows), 1)
            self.assertEqual(chat_rows[0]["title"], "Test Chat")
            self.assertEqual(chat_rows[0]["id"], "@gemini/personal/c_123")
