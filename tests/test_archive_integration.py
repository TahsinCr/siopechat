"""Application and provider integration with the local archive."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from webaiprovider.resources.chat.types import Conversation
from webaiprovider.resources.message.protocol import (
    ConversationBound,
    ResponseComplete,
    TextReplacement,
)

from accounts.shared import AccountCatalog, CatalogChoice, CatalogModel, ModelCatalogState
from tests.account_fixture import configured_application as create_application
from tests.async_support import async_fake, inline, run_sync
from tests.tui_support import immediate, terminal
from tui.history import prepare_archive_snapshot


class ArchiveIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.api = create_application(Path(self.folder.name))
        self.addCleanup(run_sync, self.api.runtime.aclose)
        self.accounts = self.api.get("accounts")
        self.gemini = self.accounts.add("gemini", "Gemini")

    def test_incremental_sidebar_pages_preserve_one_workspace_on_partial_failure(self):
        workspace = {"id": "workspace-one", "kind": "workspace", "title": "Workspace"}
        observed = []
        with terminal(account_service=self.accounts) as (view, _):
            view.sidebar_items = [workspace]
            view.refresh_projects = Mock()
            view._dispatch_ui = lambda callback: callback()
            view.list_workspaces = Mock(side_effect=OSError("workspace unavailable"))

            def list_page(_cursor, on_account_page):
                for remote in ("first", "second"):
                    item = {"id": f"@chatgpt/default/{remote}", "title": remote}
                    on_account_page({"key": "chatgpt/default"}, {"items": [None, "invalid", item]})
                    observed.append(
                        sum(row.get("kind") == "workspace" for row in view.sidebar_items)
                    )
                return {
                    "items": [],
                    "errors": ["offline"],
                    "failed_accounts": ["chatgpt/default"],
                    "cursor": None,
                }

            view.list_history_page = list_page
            with patch.object(view._reads, "submit", side_effect=inline):
                view.refresh_sidebar()
            self.assertEqual(observed, [1, 1])
            self.assertEqual(
                [item["id"] for item in view.sidebar_items if item.get("kind") == "workspace"],
                ["workspace-one"],
            )

    def test_cold_provider_callback_returns_25_message_archive_window(self):
        record = {
            "id": "@chatgpt/default/cold",
            "metadata": {},
            "messages": [
                {"id": str(i), "role": "assistant", "text": f"Answer {i}"} for i in range(100)
            ],
        }
        provider = Mock(
            _opened=True,
            opened=True,
            chats=Mock(
                get_with_responses=AsyncMock(return_value=(SimpleNamespace(metadata={}), []))
            ),
        )
        with (
            patch.object(self.accounts, "provider", return_value=provider),
            patch.object(self.accounts, "chat_record", return_value=record),
        ):
            page = run_sync(
                self.accounts.callbacks("chatgpt/default")["load_conversation"](
                    "@chatgpt/default/cold"
                )
            )
        self.assertEqual([m["id"] for m in page["messages"]], [str(i) for i in range(75, 100)])
        self.assertEqual(page["history_window"], {"start": 75, "end": 100, "total": 100})
        self.assertEqual(
            len(self.accounts.archive().get("chatgpt/default", "conversation", "cold")["messages"]),
            100,
        )

    def test_cache_type_error_is_reported_without_retrying_the_read(self):
        with terminal(account_service=self.accounts) as (view, _):
            view._dispatch_ui = lambda callback: callback()
            with (
                patch.object(
                    self.accounts, "cached_window", side_effect=TypeError("broken cache")
                ) as read,
                patch.object(view._reads, "submit", side_effect=inline),
            ):
                view.resume_conversation("@chatgpt/default/cold")
            read.assert_called_once_with("chatgpt/default", "cold", limit=25)
            self.assertEqual(view.tabs[view.active_tab]["load_error"], "broken cache")

    def test_unarchived_provider_history_is_not_truncated_into_a_fake_window(self):
        record = {
            "messages": [
                {"id": str(i), "role": "assistant", "text": f"Answer {i}"} for i in range(35)
            ]
        }
        with terminal(account_service=self.accounts) as (view, _):
            view._dispatch_ui = lambda callback: callback()
            with (
                patch.object(self.accounts, "cached_window", return_value=None),
                patch.object(view, "load_conversation", return_value=record),
                patch.object(view._reads, "submit", side_effect=inline),
            ):
                view.resume_conversation("@chatgpt/default/cold")
            self.assertEqual(len(view.messages), 35)
            self.assertIsNone(view.tabs[view.active_tab]["history_window"])

    def test_active_account_is_chosen_independently_per_provider(self):
        second = self.accounts.add("chatgpt", "Other GPT")
        self.accounts.select(second)
        self.accounts.select(self.gemini)
        self.assertEqual({x["key"] for x in self.accounts.active_accounts()}, {second, self.gemini})
        self.accounts.select("chatgpt/default")
        self.assertEqual(
            {x["key"] for x in self.accounts.active_accounts()}, {"chatgpt/default", self.gemini}
        )
        self.accounts.set_enabled("gemini", False)
        self.assertEqual([x["key"] for x in self.accounts.active_accounts()], ["chatgpt/default"])

    def test_new_chat_models_include_selected_accounts_but_existing_chat_does_not(self):
        self.accounts.select(self.gemini)
        for key, model in [("chatgpt/default", "gpt"), (self.gemini, "flash")]:
            self.accounts._catalogs[key] = (
                0,
                AccountCatalog(
                    ModelCatalogState.AVAILABLE,
                    (CatalogModel(model, model, (CatalogChoice("high", "High"),)),),
                ),
            )
        with terminal(account_service=self.accounts) as (view, _):
            view._read_in_background = immediate
            view.open_palette("models")
            self.assertEqual(
                len([x for x in view.palette_items if x["id"].startswith("model.")]), 2
            )
            view.palette_filtered = [
                next(x for x in view.palette_items if x["id"].startswith("model.account:"))
            ]
            view.execute_palette_item()
            self.assertEqual((view.account_key, view.model), ("chatgpt/default", "gpt"))
            view.conversation_id = "@chatgpt/default/one"
            view.open_palette("models")
            self.assertEqual([x["detail"].split(" · ")[0] for x in view.palette_items], ["chatgpt"])

    def test_startup_primes_cached_chat_and_project_pages(self):
        archive = self.accounts.archive()
        conversation_id = f"@{self.gemini}/cached-chat"
        project_id = f"@{self.gemini}/cached-project"
        archive.put(
            self.gemini,
            "chats",
            "",
            {"items": [{"id": conversation_id, "provider_id": "gemini", "title": "Cached"}]},
        )
        archive.put(
            self.gemini,
            "containers",
            "",
            {"items": [{"id": project_id, "name": "Cached project"}]},
        )

        with terminal(account_service=self.accounts) as (view, _):
            self.assertIn(conversation_id, {item["id"] for item in view.sidebar_items})
            self.assertEqual(view.project_items[project_id]["name"], "Cached project")

    def test_startup_cache_read_errors_do_not_prevent_view_use(self):
        with terminal(account_service=self.accounts) as (view, _):
            archive = Mock()
            archive.get.side_effect = OSError("archive temporarily unavailable")
            archive.conversations.side_effect = OSError("archive temporarily unavailable")
            archive.deleted.return_value = False
            view.archive_service = Mock(return_value=archive)
            view.list_workspaces = Mock(side_effect=OSError("workspace store unavailable"))

            view.prime_local_cache()

        self.assertEqual(view.sidebar_items, [])

    def test_general_list_refresh_cannot_move_known_notebook_chat_out_of_its_project(self):
        archive = self.api.get("archive")
        cid = "@" + self.gemini + "/c_chat"
        pid = "@" + self.gemini + "/notebooks%2Fabcdef"
        plain = {"id": cid, "provider_id": "gemini", "title": "Updated", "project_id": None}
        with terminal(account_service=self.accounts) as (view, _):
            view.sidebar_items = [dict(plain, project_id=pid, project_name="Notebook")]
            view.project_chats_loaded.add(pid)
            archive.put(self.gemini, "chats", "", {"items": [plain]})
            view.apply_archive_updates()
            self.assertEqual(view.sidebar_items[0]["project_id"], pid)
            view.list_history_page = lambda cursor, on_account_page=None: {
                "items": [plain],
                "cursor": None,
            }
            with patch.object(view._reads, "submit", side_effect=inline):
                view.refresh_sidebar()
            self.assertEqual(view.sidebar_items[0]["project_id"], pid)
            view.history_cursor = "next"
            view._read_in_background = immediate
            view.load_more_history()
            self.assertEqual(view.sidebar_items[0]["project_id"], pid)
            archive.put(
                self.gemini,
                "chats",
                "",
                {"items": [dict(plain, metadata={"project_membership_known": True})]},
            )
            view.apply_archive_updates()
            self.assertIsNone(view.sidebar_items[0]["project_id"])

    def test_stale_sync_cannot_erase_a_completed_visible_reply(self):
        archive = self.api.get("archive")
        with terminal(account_service=self.accounts) as (view, _):
            view.conversation_id = "@chatgpt/default/one"
            view.messages = [
                {"id": "old", "role": "assistant", "text": "Earlier"},
                {"role": "user", "text": "New question", "local_pending": True},
                {"role": "reasoning", "text": "Published summary", "local_pending": True},
                {"role": "assistant", "text": "New completed reply", "local_pending": True},
            ]
            view._save_active_tab()
            view.input.text = "Next draft"
            archive.put(
                "chatgpt/default",
                "conversation",
                "one",
                {"messages": [{"id": "old", "role": "assistant", "text": "Earlier"}]},
            )
            archive._state(("chatgpt/default", "conversation", "one"), "ready")
            view.apply_archive_updates()
            self.assertEqual(
                [m["text"] for m in view.messages],
                ["Earlier", "New question", "Published summary", "New completed reply"],
            )
            self.assertEqual(view.input.text, "Next draft")

    def test_cached_history_sync_status_confirms_only_after_archive_is_ready(self):
        archive = self.api.get("archive")
        account, remote = "chatgpt/default", "cached-sync"
        archive.put(account, "conversation", remote, {"messages": []})
        archive._state((account, "conversation", remote), "syncing")

        with terminal(account_service=self.accounts) as (view, _):
            tab = view.tabs[view.active_tab]
            tab.update(
                conversation_id=f"@{account}/{remote}",
                history_load_pending=True,
                history_load_complete=True,
                messages=[{"role": "assistant", "text": "Cached reply"}],
            )
            syncing_status = view.tr("Kayıtlı geçmiş · arka planda eşitleniyor")
            view.status = syncing_status
            view.show_temporary_status = Mock()

            view.apply_archive_updates()

            self.assertTrue(tab["history_load_complete"])
            self.assertEqual(view.status, syncing_status)
            view.show_temporary_status.assert_not_called()

            archive._state((account, "conversation", remote), "ready")
            view.apply_archive_updates()

            self.assertNotIn("history_load_complete", tab)
            self.assertNotIn("history_load_pending", tab)
            self.assertEqual(view.status, "")
            view.show_temporary_status.assert_called_once_with(
                view.tr("Sohbet eşitlemesi tamamlandı")
            )

            newer_status = "Yeni işlem sürüyor"
            view.status = newer_status
            tab.update(history_load_pending=True, history_load_complete=True)
            archive._state((account, "conversation", remote), "syncing")
            view.apply_archive_updates()
            archive._state((account, "conversation", remote), "ready")
            view.apply_archive_updates()

            self.assertEqual(view.status, newer_status)
            view.show_temporary_status.assert_called_once()

    def test_archive_revision_refreshes_only_the_resident_transcript_window(self):
        archive = self.api.get("archive")
        account, remote = self.gemini, "long-window"
        history = [
            {"id": f"m{i}", "role": "assistant", "text": f"message-{i}"} for i in range(1000)
        ]
        archive.put(account, "conversation", remote, {"title": "Long", "messages": history})
        archive._state((account, "conversation", remote), "ready")

        with terminal(account_service=self.accounts) as (view, _):
            view.account_key = account
            window = {"start": 400, "end": 480, "total": 1000}
            visible = [
                dict(item, _archive_ordinal=i) for i, item in enumerate(history[400:480], 400)
            ]
            tab = view.tabs[0]
            tab.update(
                conversation_id=f"@{account}/{remote}",
                account_key=account,
                history_window=window,
                history_version="old-version",
                archive_version=0,
                messages=visible,
            )
            view.messages = visible
            record = {
                key: tab.get(key)
                for key in (
                    "conversation_id",
                    "account_key",
                    "busy",
                    "archive_version",
                    "history_window",
                )
            }
            snapshot = prepare_archive_snapshot(
                archive,
                self.accounts.active_accounts(),
                [(tab, record)],
                [],
                [],
                account,
                archive.revision,
            )
            with patch.object(archive, "get", wraps=archive.get) as full_read:
                view.apply_archive_updates(snapshot)

        self.assertFalse(
            any(call.args[1:3] == ("conversation", remote) for call in full_read.call_args_list)
        )
        self.assertEqual(
            [item["_archive_ordinal"] for item in view.messages], list(range(400, 480))
        )
        self.assertEqual(tab["history_window"], window)

    def test_sync_updates_keep_draft_and_do_not_restore_deleted_first_page_rows(self):
        archive = self.api.get("archive")
        with terminal(account_service=self.accounts) as (view, _):
            view.input.text = "keep my draft"
            archive.put(
                "chatgpt/default",
                "chats",
                "",
                {"items": [{"id": "@chatgpt/default/one", "title": "Old"}]},
            )
            view.apply_archive_updates()
            self.assertTrue(view.sidebar_items)
            archive.put("chatgpt/default", "chats", "", {"items": []})
            view.apply_archive_updates()
            self.assertEqual(view.sidebar_items, [])
            self.assertEqual(view.input.text, "keep my draft")

    def test_opening_other_provider_chat_uses_its_preference_for_cached_and_cold_history(self):
        self.accounts.select(self.gemini)
        key = "chatgpt/default"
        self.accounts.remember(key, "preferred-gpt", "high")
        self.accounts._catalogs[key] = (
            0,
            AccountCatalog(
                ModelCatalogState.AVAILABLE,
                (
                    CatalogModel("old-gpt", "Old"),
                    CatalogModel("preferred-gpt", "Preferred", (CatalogChoice("high", "High"),)),
                ),
            ),
        )
        body = {"id": "@chatgpt/default/chat", "model": "old-gpt", "messages": []}
        for cached in (body, None):
            with (
                self.subTest(cached=cached is not None),
                terminal(account_service=self.accounts) as (view, _),
            ):
                view._read_in_background = immediate
                with (
                    patch.object(self.accounts, "cached", return_value=cached),
                    patch.object(self.accounts, "load", return_value=body),
                    patch.object(view._reads, "submit", side_effect=inline),
                ):
                    view.resume_conversation(body["id"])
                self.assertEqual(view.account_key, key)
                self.assertEqual(view.tabs[view.active_tab]["account_key"], key)
                self.assertEqual((view.model, view.effort), ("preferred-gpt", "high"))
                view.open_palette("models")
                self.assertEqual(
                    {i["id"] for i in view.palette_items},
                    {"model.select:old-gpt", "model.select:preferred-gpt"},
                )

    def test_unrelated_background_operation_does_not_block_sending(self):
        with terminal() as (view, _):
            view.background_jobs = 1
            view.input.text = "Hello"
            sent = Mock(return_value={"conversation_id": "new"})
            view.send_prompt = sent
            with patch.object(
                view,
                "_start_send",
                side_effect=lambda *, args, kwargs: run_sync(view.run_send, *args, **kwargs),
            ):
                view.submit_prompt()
            sent.assert_called_once()
            self.assertEqual(view.input.text, "")

    def test_cold_load_allows_another_tab_and_applies_only_to_its_owner(self):
        entered, release = threading.Event(), threading.Event()
        with terminal(account_service=self.accounts) as (view, _):
            owner = view.tabs[0]

            def load(remote):
                entered.set()
                release.wait(2)
                return {
                    "title": "Loaded",
                    "messages": [{"role": "assistant", "text": "Original tab"}],
                }

            view.load_conversation = load
            view.resume_conversation("@chatgpt/default/one")
            self.assertTrue(entered.wait(1))
            self.assertFalse(view.loading_conversation)
            self.assertTrue(owner["syncing"])
            self.assertEqual(view.conversation_id, "@chatgpt/default/one")
            view.new_tab()
            self.assertEqual(view.active_tab, 1)
            self.assertFalse(view.loading_conversation)
            view.input.text = "new draft"
            release.set()
            until = time.monotonic() + 3
            while owner.get("syncing") and time.monotonic() < until:
                time.sleep(0.01)
            self.assertFalse(owner["loading"])
            self.assertEqual(owner["title"], "Loaded")
            self.assertEqual(view.input.text, "new draft")
            self.assertIsNone(view.conversation_id)
            self.assertEqual(view.messages, [])

    def test_completed_reply_does_not_turn_into_request_failure_if_archive_write_fails(self):
        provider = self.accounts.provider(self.gemini)
        provider._opened = True

        async def stream(request):
            yield TextReplacement("Answer")
            yield ConversationBound("one")
            yield ResponseComplete()

        provider._stream_provider_events = stream
        self.accounts._providers[self.gemini] = provider
        archive = self.api.get("archive")
        archive.repository.append_turn = Mock(side_effect=OSError("disk full"))
        result = run_sync(self.accounts.send(self.gemini, None, "Question", [], Mock(), Mock()))
        self.assertTrue(result["conversation_id"].endswith("/one"))
        self.assertTrue(result["cache_warning"])

    def test_successful_file_send_keeps_metadata_without_archiving_file_content(self):
        root = Path(self.folder.name)
        source = root / "notes.txt"
        source.write_text("Research source")

        async def stream(request):
            self.assertNotIn("path", request.attachments[0])
            yield TextReplacement("Answer")
            yield ConversationBound("one")
            yield ResponseComplete()

        provider = self.accounts.provider("chatgpt/default")
        provider._opened = True
        provider._stream_provider_events = stream
        provider.attachment_policy = lambda: {"max_files": 10, "max_bytes": 1024}
        self.accounts._providers["chatgpt/default"] = provider
        self.accounts._attachment_paths["chatgpt/default", "file1"] = str(source)
        run_sync(
            self.accounts.send(
                "chatgpt/default",
                None,
                "Question",
                [{"id": "file1", "name": "notes.txt"}],
                Mock(),
                Mock(),
            )
        )
        archive = self.api.get("archive")
        resource = archive.resources("chatgpt/default", "conversation", "one")[0]
        self.assertEqual(resource["name"], "notes.txt")
        self.assertNotIn("path", resource)
        self.assertNotIn("sha256", resource)
        self.assertEqual(list(archive.files.root.glob("??/" + "?" * 64)), [])
        self.assertTrue(source.exists())

    def test_cached_startup_revalidates_active_chat_without_resetting_draft(self):
        self.accounts.load = AsyncMock(return_value={"id": "one", "messages": []})
        with terminal(account_service=self.accounts) as (view, _):
            view._read_in_background = immediate
            view.apply_archive_updates = Mock()
            view.conversation_id = "@chatgpt/default/one"
            view.input.text = "Continue drafting"
            view.refresh_open_conversation()
            self.accounts.load.assert_called_once_with(
                "@chatgpt/default/one", "chatgpt/default", force=True
            )
            view.apply_archive_updates.assert_called_once_with()
            self.assertEqual(view.input.text, "Continue drafting")
            self.assertFalse(view.loading_conversation)

    def test_delayed_refresh_uses_its_original_conversation_and_account(self):
        active_id = "@chatgpt/default/active"
        target_id = f"@{self.gemini}/new-chat"
        self.accounts.load = AsyncMock(return_value={"id": target_id, "messages": []})
        with terminal(account_service=self.accounts) as (view, _):
            view.conversation_id = active_id
            view.account_key = "chatgpt/default"
            view._read_in_background = immediate
            view.apply_archive_updates = Mock()
            view.refresh_open_conversation(target_id, self.gemini)

        self.accounts.load.assert_called_once_with(target_id, self.gemini, force=True)
        view.apply_archive_updates.assert_called_once_with()

    def test_refresh_error_is_only_shown_for_the_conversation_still_open(self):
        target_id = f"@{self.gemini}/new-chat"
        with terminal(account_service=self.accounts) as (view, _):
            view.conversation_id = "@chatgpt/default/another-chat"
            view.account_key = "chatgpt/default"
            view._read_in_background = lambda _work, _done, fail, **_kwargs: fail("offline")
            view._show_refresh_error = Mock()

            view.refresh_open_conversation(target_id, self.gemini)
            view._show_refresh_error.assert_not_called()

            view.conversation_id = target_id
            view.account_key = self.gemini
            view.refresh_open_conversation(target_id, self.gemini)

        self.assertEqual(view._show_refresh_error.call_count, 1)

    def test_restore_session_defers_conversation_hydration_until_startup(self):
        conversation_id = f"@{self.gemini}/cached"
        with terminal(account_service=self.accounts) as (view, _):
            view.resume_conversation = Mock()
            self.assertTrue(
                view.restore_session(
                    {
                        "tabs": [
                            {
                                "tab_id": "restored-tab",
                                "account_key": self.gemini,
                                "conversation_id": conversation_id,
                            }
                        ]
                    }
                )
            )

            view.resume_conversation.assert_not_called()
            restored_tab = view.tabs[view.active_tab]
            self.assertTrue(restored_tab["needs_hydration"])
            view._hydrate_restored_tab(restored_tab)

        view.resume_conversation.assert_called_once_with(conversation_id)

    def test_opening_cached_chat_starts_a_forced_provider_refresh_in_background(self):
        conversation_id = f"@{self.gemini}/c_cached"
        self.accounts.cached_window = Mock(
            return_value={
                "id": conversation_id,
                "title": "Cached chat",
                "messages": [],
                "history_window": {"start": 0, "end": 0, "total": 0},
            }
        )
        self.accounts.load = AsyncMock(return_value={"id": conversation_id, "messages": []})
        with terminal(account_service=self.accounts) as (view, _):
            view._read_in_background = immediate
            view._dispatch_ui = lambda callback: callback()
            with patch.object(view._reads, "submit", side_effect=inline):
                view.resume_conversation(conversation_id)

        self.accounts.load.assert_called_once_with(
            conversation_id, self.gemini, force=True, window=True
        )

    def test_sync_failure_status_shows_only_chatgpt_http_code(self):
        failure = {
            "account": "chatgpt/default",
            "error": "ChatGPT returned HTTP 403 for GET /backend-api/conversations/private-id",
        }
        with terminal(account_service=self.accounts) as (view, _):
            detail = view.sync_failure_detail([failure])

        self.assertEqual(detail, "ChatGPT HTTP 403")
        self.assertNotIn("private-id", detail)

    def test_cached_resume_refreshes_provider_when_archive_is_disabled(self):
        conversation_id = f"@{self.gemini}/c_cached"
        self.accounts.cached_window = Mock(
            return_value={
                "id": conversation_id,
                "title": "Cached chat",
                "messages": [{"id": "old", "role": "assistant", "text": "Cached"}],
            }
        )
        self.accounts.load = AsyncMock(
            return_value={
                "id": conversation_id,
                "title": "Cached chat",
                "messages": [
                    {"id": "old", "role": "assistant", "text": "Cached"},
                    {"id": "new", "role": "assistant", "text": "Refreshed"},
                ],
            }
        )
        with terminal(account_service=self.accounts) as (view, _):
            view._dispatch_ui = lambda callback: callback()
            view.archive_service = Mock(return_value=None)
            with patch.object(view._reads, "submit", side_effect=inline):
                view.resume_conversation(conversation_id)

        self.accounts.load.assert_called_once_with(
            conversation_id, self.gemini, window=True, window_limit=25
        )
        self.assertIn("Refreshed", [message["text"] for message in view.messages])

    def test_active_archive_pointer_survives_restart_and_can_be_cleared(self):
        archive = self.api.get("archive")
        archive.put(
            self.gemini, "conversation", "one", {"id": "one", "title": "Saved", "messages": []}
        )
        self.accounts.set_active(self.gemini, "one")
        self.assertEqual(self.accounts.cached(self.gemini)["title"], "Saved")
        self.accounts.set_active(self.gemini, None)
        self.assertIsNone(self.accounts.cached(self.gemini))
        self.assertEqual(archive.conversations(self.gemini)[0]["title"], "Saved")

    def test_sidebar_icons_open_labels_and_project_names_are_separate_fragments(self):
        with terminal(account_service=self.accounts) as (view, _):
            view.sidebar_items = [
                {"id": "@chatgpt/default/one", "provider_id": "chatgpt", "title": "GPT chat"},
                {"id": "@" + self.gemini + "/two", "provider_id": "gemini", "title": "Gemini chat"},
            ]
            view.project_items = {
                "@chatgpt/default/project": {"name": "Research", "provider_id": "chatgpt"}
            }
            view.tabs[0]["conversation_id"] = "@chatgpt/default/one"
            fragments = list(view.render_sidebar())
            self.assertTrue(
                any(
                    style == "class:provider.gemini" and text == "✦ "
                    for style, text, *_ in fragments
                )
            )
            self.assertTrue(
                any(
                    style == "class:provider.chatgpt" and text == "◎ "
                    for style, text, *_ in fragments
                )
            )
            self.assertTrue(
                any(
                    "class:sidebar.open" in style and "GPT chat" in text
                    for style, text, *_ in fragments
                )
            )
            self.assertFalse(any("@chatgpt/" in text for _, text, *_ in fragments))
            self.assertTrue(any("class:tab.open" in style for style, _, *_ in view.render_tabs()))

    def test_read_returns_saved_conversation_while_remote_is_slow(self):
        archive = self.api.get("archive")
        archive.put(
            self.gemini, "conversation", "one", {"id": "one", "title": "Saved", "messages": []}
        )
        release = threading.Event()

        def get_chat(remote):
            release.wait(2)
            return Conversation(remote, "Remote")

        provider = self.accounts.provider(self.gemini)
        provider._opened = True
        provider._get_chat_data = async_fake(get_chat)
        self.accounts._providers[self.gemini] = provider
        started = time.monotonic()
        try:
            self.assertEqual(run_sync(self.accounts.load("one", self.gemini))["title"], "Saved")
            self.assertLess(time.monotonic() - started, 0.1)
        finally:
            release.set()
            until = time.monotonic() + 3
            while archive._pending and time.monotonic() < until:
                time.sleep(0.01)
