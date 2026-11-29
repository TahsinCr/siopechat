"""Deletion, tombstone recovery and cached-history merging without remote traffic."""

import asyncio
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from webaiprovider import Capability, RemoteNotFound, WebAIProviderError

from accounts import identity
from archive import Archive, Files, SQLiteRepository, merge_conversation
from bootstrap import create_application
from tests.async_support import async_fake, run_sync
from tests.tui_support import terminal


def message(role, text, **extra):
    return {"role": role, "text": text, **extra}


class HistoryTests(unittest.TestCase):
    def test_older_remote_history_is_prepended_and_new_local_turns_remain(self):
        remote = {
            "messages": [message("user", "old", id="u1"), message("assistant", "answer", id="a1")]
        }
        local = {
            "messages": [
                message("user", "new", local_pending=True),
                message("assistant", "new answer", local_pending=True),
            ]
        }
        merged = merge_conversation(remote, local)
        self.assertEqual(
            [m["text"] for m in merged["messages"]], ["old", "answer", "new", "new answer"]
        )
        self.assertEqual(merge_conversation(remote, merged), merged)

    def test_confirmed_turns_are_not_duplicated_and_local_paths_and_thoughts_survive(self):
        remote = {
            "messages": [message("user", "hello", id="u"), message("assistant", "answer", id="a")]
        }
        local = {
            "messages": [
                message("user", "hello", local_pending=True, resources=[{"path": "files/a"}]),
                message("reasoning", "summary", local_pending=True),
                message("assistant", "answer", local_pending=True),
            ]
        }
        merged = merge_conversation(remote, local)
        self.assertEqual([m["text"] for m in merged["messages"]], ["hello", "summary", "answer"])
        self.assertEqual(merged["messages"][0]["resources"][0]["path"], "files/a")
        self.assertNotIn("local_pending", merged["messages"][-1])
        self.assertEqual(merge_conversation(remote, merged), merged)

    def test_repeated_prompt_occurrences_and_edited_provider_message_keep_order(self):
        remote = {
            "messages": [
                message("user", "again", id="1"),
                message("assistant", "one", id="2"),
                message("user", "again", id="3"),
                message("assistant", "edited", id="4"),
            ]
        }
        local = {
            "messages": [
                message("user", "again", id="1"),
                message("assistant", "one", id="2"),
                message("user", "again", id="3"),
                message("assistant", "old", id="4"),
                message("user", "next", local_pending=True),
            ]
        }
        result = merge_conversation(remote, local)
        self.assertEqual(
            [x["text"] for x in result["messages"]], ["again", "one", "again", "edited", "next"]
        )

    def test_partially_visible_remote_answer_is_not_duplicated_with_complete_local_answer(self):
        remote = {
            "messages": [message("user", "question", id="u"), message("assistant", "part", id="a")]
        }
        local = {
            "messages": [
                message("user", "question", local_pending=True),
                message("assistant", "partial completed answer", local_pending=True),
            ]
        }
        merged = merge_conversation(remote, local)
        self.assertEqual(
            [m["text"] for m in merged["messages"]], ["question", "partial completed answer"]
        )

    def test_partial_remote_window_does_not_discard_older_archived_messages(self):
        local = {"messages": [message("user", str(i), id="m" + str(i)) for i in range(1200)]}
        remote = {
            "history_complete": False,
            "messages": [message("user", str(i), id="m" + str(i)) for i in range(600, 1220)],
        }
        merged = merge_conversation(remote, local)
        self.assertEqual([m["text"] for m in merged["messages"]], [str(i) for i in range(1220)])


class DeleteAndCacheTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.api = create_application(self.root)
        self.addCleanup(run_sync, self.api.runtime.aclose)
        self.accounts = self.api.get("accounts")
        self.archive = self.accounts.archive()
        self.key = self.accounts.add("gemini", "Fixture")
        self.provider = Mock(
            capabilities={Capability.DELETE, Capability.PROJECT_DELETE},
            opened=True,
            close=AsyncMock(),
            chats=Mock(delete=AsyncMock(), get=AsyncMock(), get_with_responses=AsyncMock()),
            projects=Mock(delete=AsyncMock(), get=AsyncMock()),
        )
        self.accounts._providers[self.key] = self.provider

    def seed(self):
        chat = {
            "id": identity(self.key, "c_abc"),
            "project_id": identity(self.key, "notebooks/abcdef"),
            "messages": [message("user", "saved")],
            "title": "saved",
        }
        self.archive.put(self.key, "conversation", "c_abc", chat)
        self.archive.put(self.key, "chats", "", {"items": [chat], "cursor": None})
        self.archive.put(
            self.key,
            "containers",
            "",
            {"items": [{"id": identity(self.key, "notebooks/abcdef"), "name": "Notebook"}]},
        )
        return chat

    def test_remote_chat_delete_removes_archive(self):
        chat = self.seed()
        result = run_sync(self.accounts.delete(chat["id"], self.key))
        self.provider.chats.delete.assert_called_once_with("c_abc")
        self.assertIn(chat["id"], result["removed"])
        self.assertIsNone(self.accounts.cached(self.key, "c_abc"))
        self.assertEqual(self.archive.get(self.key, "chats", "")["items"], [])
        self.archive.put(self.key, "chats", "", {"items": [chat]})
        self.assertEqual(self.archive.get(self.key, "chats", "")["items"], [])
        cold = run_sync(
            self.archive.read(self.key, "chats", "next", async_fake(lambda: {"items": [chat]}))
        )
        self.assertEqual(cold["items"], [])
        reopened = Archive(
            SQLiteRepository(self.root / "data/archive.sqlite3"), Files(self.root / "data/files")
        )
        try:
            self.assertTrue(reopened.deleted(self.key, "conversation", "c_abc"))
        finally:
            run_sync(reopened.aclose)

    def test_project_delete_cascades_known_members_and_preserves_other_accounts(self):
        chat = self.seed()
        for index in range(5):
            remote = f"c_member_{index}"
            self.archive.put(
                self.key, "conversation", remote, dict(chat, id=identity(self.key, remote))
            )
        active = peak = 0
        lock = threading.Lock()

        def missing(_remote, **_kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.02)
                raise RemoteNotFound("deleted upstream")
            finally:
                with lock:
                    active -= 1

        self.provider.chats.get = AsyncMock(side_effect=async_fake(missing))
        self.archive.put("chatgpt/default", "conversation", "c_abc", {"title": "other"})
        result = run_sync(
            self.accounts.delete(identity(self.key, "notebooks/abcdef"), self.key, "container")
        )
        self.assertIn(chat["id"], result["removed"])
        self.assertEqual(self.provider.chats.get.call_count, 6)
        self.assertEqual(peak, 4)
        self.assertIsNone(self.archive.get(self.key, "conversation", "c_abc"))
        self.assertEqual(
            self.archive.get("chatgpt/default", "conversation", "c_abc")["title"], "other"
        )

    def test_project_delete_does_not_tombstone_surviving_or_unknown_chats(self):
        for outcome in (SimpleNamespace(metadata={}), WebAIProviderError("offline")):
            with self.subTest(outcome=outcome):
                self.seed()
                self.provider.chats.get = (
                    AsyncMock(return_value=outcome)
                    if not isinstance(outcome, Exception)
                    else AsyncMock(side_effect=outcome)
                )
                run_sync(
                    self.accounts.delete(
                        identity(self.key, "notebooks/abcdef"), self.key, "container"
                    )
                )
                self.assertFalse(self.archive.deleted(self.key, "conversation", "c_abc"))
                self.assertIsNotNone(self.archive.get(self.key, "conversation", "c_abc"))

    def test_server_confirmed_missing_chat_is_tombstoned_but_network_failure_is_not(self):
        self.seed()
        self.provider.chats.get_with_responses = Mock(
            side_effect=RemoteNotFound("deleted upstream")
        )
        with self.assertRaises(RemoteNotFound):
            run_sync(self.accounts.load(identity(self.key, "c_missing"), self.key, force=True))
        self.assertTrue(self.archive.deleted(self.key, "conversation", "c_missing"))
        self.provider.chats.get_with_responses.side_effect = RuntimeError("offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            run_sync(self.accounts.load(identity(self.key, "c_network"), self.key, force=True))
        self.assertFalse(self.archive.deleted(self.key, "conversation", "c_network"))

    def test_delete_already_missing_upstream_still_cleans_the_archive(self):
        chat = self.seed()
        self.provider.chats.delete.side_effect = RemoteNotFound("already deleted")
        self.provider.chats.get = AsyncMock(side_effect=RemoteNotFound("missing"))
        run_sync(self.accounts.delete(chat["id"], self.key))
        self.assertIsNone(self.accounts.cached(self.key, "c_abc"))

    def test_missing_delete_route_is_not_evidence_that_the_conversation_is_gone(self):
        chat = self.seed()
        self.provider.chats.delete.side_effect = RemoteNotFound("missing route")
        self.provider.chats.get = AsyncMock(return_value=object())
        with self.assertRaisesRegex(WebAIProviderError, "uzak ve yerel kayıt korundu"):
            run_sync(self.accounts.delete(chat["id"], self.key))
        self.assertIsNotNone(self.accounts.cached(self.key, "c_abc"))
        self.assertFalse(self.archive.deleted(self.key, "conversation", "c_abc"))

    def test_remote_failure_does_not_remove_local_history(self):
        chat = self.seed()
        self.provider.chats.delete.side_effect = RuntimeError("offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            run_sync(self.accounts.delete(chat["id"], self.key))
        self.assertEqual(self.accounts.cached(self.key, "c_abc")["title"], "saved")
        self.assertFalse(self.archive.deleted(self.key, "conversation", "c_abc"))

    def test_inflight_history_fetch_merges_new_send_instead_of_discarding_older_history(self):
        entered, release = threading.Event(), threading.Event()

        def fetch():
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test barrier")
            return {"messages": [message("user", "older", id="old")]}

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(
                partial(run_sync, self.archive.read),
                self.key,
                "conversation",
                "c_abc",
                async_fake(fetch),
            )
            try:
                self.assertTrue(entered.wait(1))
                self.archive.put(
                    self.key,
                    "conversation",
                    "c_abc",
                    {"messages": [message("user", "new", local_pending=True)]},
                )
            finally:
                release.set()
            self.assertEqual([x["text"] for x in future.result(2)["messages"]], ["older", "new"])

    def test_deleted_record_cannot_return_from_inflight_fetch(self):
        self.seed()
        entered, release = threading.Event(), threading.Event()

        def fetch():
            entered.set()
            release.wait(3)
            return {"messages": [message("user", "stale")]}

        run_sync(self.archive.read(self.key, "conversation", "c_abc", async_fake(fetch)))
        try:
            self.assertTrue(entered.wait(1))
            run_sync(self.accounts.delete(identity(self.key, "c_abc"), self.key))
        finally:
            release.set()
        with self.archive._lock:
            pending = list(self.archive._pending.values())
        for future in pending:
            run_sync(asyncio.wait_for(future, 2))
        self.assertIsNone(self.archive.get(self.key, "conversation", "c_abc"))

    def test_cached_resume_shows_history_and_keeps_composer_usable_before_network(self):
        self.provider.capabilities = frozenset()
        chat = self.seed()
        with terminal(account_service=self.accounts) as (view, _):
            with (
                patch.object(view, "_read_in_background") as background,
                patch.object(view, "refresh_provider_catalog"),
            ):
                view.resume_conversation(chat["id"])
                self.assertFalse(view.loading_conversation)
                deadline = time.monotonic() + 2
                while (not view.messages or not background.called) and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(view.messages[0]["text"], "saved")
                self.assertEqual(view.conversation_id, chat["id"])
                background.assert_called_once()
                self.assertTrue(view.tabs[view.active_tab]["syncing"])

    def test_cold_load_invalidates_new_chat_placeholder_and_preserves_load_error(self):
        entered, release = threading.Event(), threading.Event()
        self.provider.capabilities = frozenset()

        def load(*_args, **_kwargs):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test barrier")
            raise RuntimeError("offline")

        with terminal(account_service=self.accounts) as (view, _):
            self.assertIn("Yeni bir sohbet", view.render_transcript())
            with (
                patch.object(self.accounts, "load", side_effect=load),
                patch.object(view, "refresh_provider_catalog"),
            ):
                view.resume_conversation(identity(self.key, "c_cold"))
                try:
                    self.assertTrue(entered.wait(1))
                    loading = view.render_transcript()
                    self.assertIn("Loading conversation", loading)
                    self.assertNotIn("Yeni bir sohbet", loading)
                finally:
                    release.set()
                deadline = time.monotonic() + 2
                while (
                    not view.tabs[view.active_tab].get("load_error") and time.monotonic() < deadline
                ):
                    time.sleep(0.01)
                failed = view.render_transcript()
                self.assertIn("Conversation load failed: offline", failed)
                self.assertNotIn("Yeni bir sohbet", failed)

    def test_sidebar_does_not_repeat_account_authentication_error_per_cached_project(self):
        remote = "g-p-auth-required"
        key = self.key, "container", remote
        self.archive._state(key, "error", "Kayıtlı oturum yok; Hesaplar bölümünden doğrulayın")

        with terminal(account_service=self.accounts) as (view, _):
            self.assertNotIn(key, view._sidebar_sync_states())
            self.archive._state(key, "error", "HTTP 500: provider unavailable")
            self.assertEqual(view._sidebar_sync_states()[key], "error")

    def test_cold_history_does_not_replace_an_inflight_response_or_a_typed_draft(self):
        entered, release = threading.Event(), threading.Event()
        self.provider.capabilities = frozenset()

        def load(value, key, force=False, **options):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test barrier")
            return {"messages": [message("assistant", "old history")], "title": "Hydrated"}

        with terminal(account_service=self.accounts) as (view, _):
            with (
                patch.object(self.accounts, "load", side_effect=load),
                patch.object(view, "refresh_provider_catalog"),
            ):
                view.resume_conversation(identity(self.key, "c_abc"))
                try:
                    self.assertTrue(entered.wait(1))
                    self.assertFalse(view.loading_conversation)
                    self.assertEqual(view.conversation_id, identity(self.key, "c_abc"))
                    view.input.text = "typed draft"
                    view.busy = True
                    view.tabs[view.active_tab]["busy"] = True
                    view.messages = [
                        message("user", "new question"),
                        message("assistant", "streaming"),
                    ]
                    view.tabs[view.active_tab]["messages"] = view.messages
                finally:
                    release.set()
                until = time.monotonic() + 2
                while view.tabs[view.active_tab].get("syncing") and time.monotonic() < until:
                    time.sleep(0.005)
                self.assertEqual(view.messages[-1]["text"], "streaming")
                self.assertEqual(view.input.text, "typed draft")
                view.busy = False
                view.tabs[view.active_tab]["busy"] = False

    def test_delete_confirmation_defaults_to_cancel(self):
        self.provider.capabilities = {Capability.DELETE}
        chat = self.seed()
        with terminal(account_service=self.accounts) as (view, _):
            view.conversation_id = chat["id"]
            with patch.object(view.forms, "confirm") as opened:
                view.delete_record()
                self.assertEqual(opened.call_args.args[0], "Sohbeti sil")
                self.provider.chats.delete.assert_not_called()
