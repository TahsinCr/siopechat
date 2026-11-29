"""Message mutation durability, tab ownership and asynchronous UI behavior."""

import asyncio
import json
import tempfile
import threading
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from webaiprovider.core.timing import SendTiming
from webaiprovider.resources.chat.types import Conversation
from webaiprovider.resources.message.protocol import (
    ConversationBound,
    MessageMetadata,
    ResponseComplete,
    TextReplacement,
)
from webaiprovider.resources.message.types import Content, MessageAction, MessageData
from webaiprovider.resources.project.types import ProjectData

from archive import Archive, Files, SQLiteRepository, merge_conversation
from tests.account_fixture import configured_application
from tests.async_support import async_fake, inline, run_sync
from tests.tui_support import immediate, terminal
from tui.markdown import transcript_fragments, visible_chat_message, visible_chat_messages


class MutationArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.archive = Archive(SQLiteRepository(root / "archive.sqlite3"), Files(root / "files"))
        self.addCleanup(run_sync, self.archive.aclose)

    def test_provider_refresh_keeps_reply_settings_and_files_through_sqlite_reload(self):

        local = {
            "messages": [
                {
                    "id": "answer",
                    "role": "assistant",
                    "text": "Done",
                    "metadata": {
                        "model": "model-a",
                        "effort": "high",
                        "files": [
                            {
                                "url": "sandbox:/mnt/data/result.csv",
                                "name": "result.csv",
                                "size_bytes": 17,
                            }
                        ],
                        "sources": [{"title": "Reference", "url": "https://example.com/source"}],
                    },
                }
            ]
        }
        remote = {
            "messages": [
                {
                    "id": "answer",
                    "role": "assistant",
                    "text": "Done",
                    "metadata": {"native": {"id": "answer"}},
                }
            ]
        }
        value = merge_conversation(remote, local)
        self.archive.put("chatgpt/default", "conversation", "chat", value)
        stored = self.archive.get("chatgpt/default", "conversation", "chat")
        visible = visible_chat_messages(stored["messages"])
        self.assertEqual(visible[-1]["_files"][0]["size_bytes"], 17)
        self.assertIn("result.csv", visible[-1]["text"])
        self.assertEqual(
            dict(visible[-1]["_response_settings"]), {"Model": "model-a", "Effort": "high"}
        )
        self.assertEqual(
            visible[-1]["_thinking_sources"],
            ({"title": "Reference", "url": "https://example.com/source"},),
        )

    def test_chatgpt_search_groups_remain_answer_sources_after_sqlite_reload(self):
        from tui.markdown import MessageRenderer

        message = {
            "id": "answer",
            "role": "assistant",
            "text": "Published answer",
            "metadata": {
                "metadata": {
                    "search_result_groups": [
                        {
                            "domain": "docs.example",
                            "entries": [
                                {
                                    "title": "Official documentation",
                                    "url": "https://docs.example/guide",
                                    "snippet": "Published citation excerpt",
                                }
                            ],
                        }
                    ]
                }
            },
        }
        self.archive.put(
            "chatgpt/default", "conversation", "chat", {"title": "Chat", "messages": [message]}
        )

        visible = visible_chat_messages(
            self.archive.get("chatgpt/default", "conversation", "chat")["messages"]
        )

        self.assertEqual([item["role"] for item in visible], ["assistant"])
        self.assertEqual(
            visible[0]["_thinking_sources"],
            (
                {
                    "title": "Official documentation",
                    "url": "https://docs.example/guide",
                    "description": "Published citation excerpt",
                },
            ),
        )
        self.assertEqual(visible[0]["text"], "Published answer")
        rendered, _ = MessageRenderer().transcript(visible, 80, show_reasoning=True)
        self.assertNotIn("Düşünme özeti", rendered)
        self.assertNotIn("Official documentation", rendered)
        self.assertIn("Published answer", rendered)

    def test_read_started_before_edit_cannot_restore_old_tail_or_pending_messages(self):
        old = {
            "title": "Chat",
            "messages": [
                {"id": "u", "role": "user", "text": "Old"},
                {"id": "a", "role": "assistant", "text": "Old answer"},
                {"id": "pending", "role": "user", "text": "Obsolete", "local_pending": True},
            ],
        }
        fresh = {
            "title": "Chat",
            "messages": [
                {"id": "edited", "role": "user", "text": "Changed"},
                {"id": "new", "role": "assistant", "text": "New answer"},
            ],
        }
        self.archive.put("chatgpt/default", "conversation", "chat", old)
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def fetch():
            started.set()
            if not release.wait(3):
                raise RuntimeError("test release timeout")
            return old

        run_sync(
            self.archive.read(
                "chatgpt/default", "conversation", "chat", async_fake(fetch), force=True, wait=False
            )
        )
        self.assertTrue(started.wait(2))
        future = next(iter(self.archive._pending.values()))
        self.archive.replace_history("chatgpt/default", "chat", fresh)
        release.set()
        run_sync(asyncio.wait_for(future, 3))
        self.assertEqual(
            self.archive.get("chatgpt/default", "conversation", "chat")["messages"],
            fresh["messages"],
        )

    def test_partial_rewrite_retains_sql_prefix_and_removes_only_replaced_suffix(self):
        old = [{"id": str(i), "role": "assistant", "text": str(i)} for i in range(10)]
        self.archive.put(
            "gemini/account", "conversation", "chat", {"title": "Chat", "messages": old}
        )
        revised = [old[5], {"id": "replacement", "role": "assistant", "text": "Changed"}]
        self.archive.replace_history(
            "gemini/account",
            "chat",
            {
                "title": "Chat",
                "history_complete": False,
                "messages": revised,
            },
        )
        self.assertEqual(
            self.archive.get("gemini/account", "conversation", "chat")["messages"],
            old[:5] + revised,
        )

    def test_partial_edit_can_replace_the_first_returned_turn_without_losing_older_sql_rows(self):
        old = [
            {"id": "older", "role": "user", "text": "Keep"},
            {"id": "edited", "role": "user", "text": "Old prompt"},
            {"id": "answer", "role": "assistant", "text": "Old answer"},
        ]
        self.archive.put("gemini/account", "conversation", "chat", {"messages": old})
        revised = [
            {"id": "new-user", "role": "user", "text": "Changed"},
            {"id": "new-answer", "role": "assistant", "text": "New answer"},
        ]
        self.archive.replace_history(
            "gemini/account",
            "chat",
            {"history_complete": False, "messages": revised},
            replaced_message_id="edited",
        )
        self.assertEqual(
            self.archive.get("gemini/account", "conversation", "chat")["messages"],
            old[:1] + revised,
        )

    def test_repeated_local_retries_are_saved_in_sqlite_order(self):
        self.archive.put(
            "chatgpt/default",
            "conversation",
            "chat",
            {
                "messages": [
                    {"id": "user", "role": "user", "text": "Prompt"},
                    {"id": "answer-1", "role": "assistant", "text": "First answer"},
                ]
            },
        )
        for previous, current, text in (
            ("answer-1", "answer-2", "Second answer"),
            ("answer-2", "answer-3", "Third answer"),
        ):
            self.archive.replace_history(
                "chatgpt/default",
                "chat",
                {
                    "messages": [
                        {"id": "user", "role": "user", "text": "Prompt"},
                        {"id": current, "role": "assistant", "text": text},
                    ]
                },
                retry_message_id=previous,
                new_message_id=current,
            )

        versions = [
            self.archive.response_version("chatgpt/default", "chat", "answer-3", index)
            for index in (1, 2, 3)
        ]
        self.assertEqual(
            [item["message"]["text"] for item in versions],
            ["First answer", "Second answer", "Third answer"],
        )
        self.assertEqual([item["current_index"] for item in versions], [3, 3, 3])

    def test_retry_versions_capture_the_complete_turn_and_discard_later_turns(self):
        old_messages = [
            {"id": "user-0", "role": "user", "text": "Earlier prompt"},
            {"id": "answer-0", "role": "assistant", "text": "Earlier answer"},
            {"id": "user-1", "role": "user", "text": "Retry this prompt"},
            {"id": "thought-1", "role": "reasoning", "text": "Old thought"},
            {
                "id": "commentary-1",
                "role": "assistant",
                "channel": "commentary",
                "text": "Old progress",
            },
            {
                "id": "answer-1",
                "role": "assistant",
                "channel": "final",
                "text": "Old answer",
            },
            {"id": "user-2", "role": "user", "text": "Later prompt"},
            {"id": "answer-2", "role": "assistant", "text": "Later answer"},
        ]
        self.archive.put("chatgpt/default", "conversation", "chat", {"messages": old_messages})
        new_messages = [
            old_messages[0],
            old_messages[1],
            old_messages[2],
            {"id": "thought-new", "role": "reasoning", "text": "New thought"},
            {
                "id": "commentary-new",
                "role": "assistant",
                "channel": "commentary",
                "text": "New progress",
            },
            {
                "id": "answer-new",
                "role": "assistant",
                "channel": "final",
                "text": "New answer",
            },
            old_messages[6],
            old_messages[7],
        ]
        self.archive.replace_history(
            "chatgpt/default",
            "chat",
            {"messages": new_messages},
            retry_message_id="answer-1",
            new_message_id="answer-new",
        )

        current = self.archive.get("chatgpt/default", "conversation", "chat")["messages"]
        self.assertEqual(
            [message["id"] for message in current],
            ["user-0", "answer-0", "user-1", "thought-new", "commentary-new", "answer-new"],
        )
        old_version = self.archive.response_version("chatgpt/default", "chat", "answer-new", 1)
        new_version = self.archive.response_version("chatgpt/default", "chat", "answer-new", 2)
        self.assertEqual(
            [message["id"] for message in old_version["messages"]],
            ["thought-1", "commentary-1", "answer-1"],
        )
        self.assertEqual(
            [message["id"] for message in new_version["messages"]],
            ["thought-new", "commentary-new", "answer-new"],
        )
        self.assertEqual(
            new_version["current_message_ids"], tuple(message["id"] for message in current[3:])
        )
        window = self.archive.conversation_window("chatgpt/default", "chat", limit=20)
        versioned = [
            message for message in window["messages"] if "_response_version_index" in message
        ]
        self.assertEqual(
            [
                (
                    message["id"],
                    message["_response_version_index"],
                    message["_response_version_count"],
                )
                for message in versioned
            ],
            [("answer-new", 2, 2)],
        )

    def test_partial_retry_keeps_prompt_and_replaces_the_archived_tail(self):
        self.archive.put(
            "gemini/account",
            "conversation",
            "chat",
            {
                "messages": [
                    {"id": "user", "role": "user", "text": "Prompt"},
                    {"id": "thought-old", "role": "reasoning", "text": "Old thought"},
                    {"id": "answer-old", "role": "assistant", "text": "Old answer"},
                    {"id": "later-user", "role": "user", "text": "Later prompt"},
                    {"id": "later-answer", "role": "assistant", "text": "Later answer"},
                ]
            },
        )
        self.archive.replace_history(
            "gemini/account",
            "chat",
            {
                "history_complete": False,
                "messages": [
                    {"id": "thought-new", "role": "reasoning", "text": "New thought"},
                    {"id": "answer-new", "role": "assistant", "text": "New answer"},
                ],
            },
            retry_message_id="answer-old",
            new_message_id="answer-new",
        )

        self.assertEqual(
            [
                message["id"]
                for message in self.archive.get("gemini/account", "conversation", "chat")[
                    "messages"
                ]
            ],
            ["user", "thought-new", "answer-new"],
        )
        self.assertEqual(
            [
                message["id"]
                for message in self.archive.response_version(
                    "gemini/account", "chat", "answer-new", 1
                )["messages"]
            ],
            ["thought-old", "answer-old"],
        )

    def test_provider_refresh_keeps_locally_captured_retry_versions(self):
        self.archive.put(
            "chatgpt/default",
            "conversation",
            "chat",
            {
                "messages": [
                    {"id": "user", "role": "user"},
                    {"id": "answer-1", "role": "assistant", "text": "Local old"},
                ]
            },
        )
        self.archive.replace_history(
            "chatgpt/default",
            "chat",
            {
                "messages": [
                    {"id": "user", "role": "user"},
                    {"id": "answer-2", "role": "assistant", "text": "Current"},
                ]
            },
            retry_message_id="answer-1",
            new_message_id="answer-2",
        )
        self.archive.put(
            "chatgpt/default",
            "conversation",
            "chat",
            {
                "messages": [
                    {"id": "user", "role": "user"},
                    {"id": "answer-2", "role": "assistant", "text": "Current"},
                ]
            },
        )

        versions = [
            self.archive.response_version("chatgpt/default", "chat", "answer-2", index)
            for index in (1, 2)
        ]
        self.assertEqual(
            [item["message"]["text"] for item in versions],
            ["Local old", "Current"],
        )
        self.assertEqual([item["current_index"] for item in versions], [2, 2])


class MutationAccountsTests(unittest.TestCase):
    def test_confirmed_edit_replaces_archive_and_keeps_account_and_project_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            api = configured_application(Path(folder))
            try:
                accounts = api.get("accounts")
                archive = accounts.archive()
                archive.put(
                    "chatgpt/default",
                    "conversation",
                    "chat",
                    {
                        "id": "chat",
                        "title": "Chat",
                        "messages": [
                            {"id": "old-user", "role": "user", "text": "Original"},
                            {"id": "old-answer", "role": "assistant", "text": "Old answer"},
                        ],
                    },
                )
                received = []
                edited = False

                async def stream(request):
                    nonlocal edited
                    received.append(request)
                    edited = True
                    yield ConversationBound("chat")
                    yield TextReplacement("New answer", "final")
                    yield MessageMetadata("new-answer", "new-user")
                    yield ResponseComplete()

                def get_chat(remote):
                    if not edited:
                        return Conversation(
                            remote,
                            "Chat",
                            (
                                MessageData(
                                    "old-user",
                                    "user",
                                    (Content("text", "Original"),),
                                    actions=("edit",),
                                ),
                                MessageData(
                                    "old-answer",
                                    "assistant",
                                    (Content("text", "Old answer"),),
                                    actions=("retry", "branch"),
                                ),
                            ),
                        )
                    return Conversation(
                        remote,
                        "Chat",
                        (
                            MessageData(
                                "new-user",
                                "user",
                                (Content("text", "Changed"),),
                                actions=("edit",),
                            ),
                            MessageData(
                                "new-answer",
                                "assistant",
                                (Content("text", "New answer"),),
                                actions=("retry", "branch"),
                            ),
                        ),
                        project=ProjectData("g-p-work", ""),
                    )

                provider = accounts.provider("chatgpt/default")
                provider._opened = True
                provider._stream_provider_events = stream
                provider._get_chat_data = async_fake(get_chat)
                accounts._providers["chatgpt/default"] = provider
                result = run_sync(
                    accounts.send(
                        "chatgpt/default",
                        "chat",
                        "Changed",
                        [],
                        lambda event: None,
                        lambda connection: None,
                        action="edit",
                        message_id="old-user",
                    )
                )
                self.assertEqual(received[0].action, MessageAction.EDIT)
                saved = archive.get("chatgpt/default", "conversation", "chat")
                self.assertEqual([m["id"] for m in saved["messages"]], ["new-user", "new-answer"])
                self.assertEqual(saved["project_id"], "@chatgpt/default/g-p-work")
                self.assertEqual(result["conversation_id"], "@chatgpt/default/chat")
                self.assertEqual(result["history"]["messages"][-1]["text"], "New answer")
            finally:
                run_sync(api.runtime.aclose)

    def test_grok_confirmed_edit_replaces_archive_and_preserves_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            api = configured_application(Path(folder))
            try:
                accounts = api.get("accounts")
                grok = accounts.add("grok", "Grok Account")
                accounts.select(grok)
                archive = accounts.archive()
                archive.put(
                    grok,
                    "conversation",
                    "grok-chat",
                    {
                        "id": "grok-chat",
                        "title": "Grok Chat",
                        "messages": [
                            {
                                "id": "u0",
                                "role": "user",
                                "text": "Old question",
                                "actions": ["edit"],
                            },
                            {
                                "id": "a0",
                                "role": "assistant",
                                "text": "Old answer",
                                "actions": ["retry"],
                            },
                        ],
                    },
                )
                received = []
                edited = False

                async def stream(request):
                    nonlocal edited
                    received.append(request)
                    edited = True
                    yield ConversationBound("grok-chat")
                    yield TextReplacement("Edited answer", "final")
                    yield MessageMetadata("a1", "u1")
                    yield ResponseComplete()

                def get_chat(remote):
                    if not edited:
                        return Conversation(
                            remote,
                            "Grok Chat",
                            (
                                MessageData(
                                    "u0",
                                    "user",
                                    (Content("text", "Old question"),),
                                    actions=("edit",),
                                ),
                                MessageData(
                                    "a0",
                                    "assistant",
                                    (Content("text", "Old answer"),),
                                    actions=("retry",),
                                ),
                            ),
                        )
                    return Conversation(
                        remote,
                        "Grok Chat",
                        (
                            MessageData(
                                "u1",
                                "user",
                                (Content("text", "Edited question"),),
                                actions=("edit",),
                            ),
                            MessageData(
                                "a1",
                                "assistant",
                                (Content("text", "Edited answer"),),
                                actions=("retry",),
                            ),
                        ),
                    )

                provider = accounts.provider(grok)
                provider._opened = True
                provider._stream_provider_events = stream
                provider._get_chat_data = async_fake(get_chat)
                accounts._providers[grok] = provider
                result = run_sync(
                    accounts.send(
                        grok,
                        "grok-chat",
                        "Edited question",
                        [],
                        lambda event: None,
                        lambda connection: None,
                        action="edit",
                        message_id="u0",
                    )
                )
                self.assertEqual(received[0].action, MessageAction.EDIT)
                self.assertEqual(received[0].message_id, "u0")
                saved = archive.get(grok, "conversation", "grok-chat")
                self.assertEqual([m["id"] for m in saved["messages"]], ["u1", "a1"])
                self.assertEqual(result["history"]["messages"][0]["text"], "Edited question")
                self.assertEqual(result["history"]["messages"][1]["text"], "Edited answer")
                self.assertEqual(result["history"]["messages"][0]["actions"], ["edit"])
                self.assertEqual(result["history"]["messages"][1]["actions"], ["retry"])
            finally:
                run_sync(api.runtime.aclose)

    def test_pending_branch_reopens_offline_and_binds_only_after_accepted_first_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            api = configured_application(Path(folder))
            self.addCleanup(run_sync, api.runtime.aclose)
            accounts = api.get("accounts")
            archive = accounts.archive()
            source = {
                "title": "Source",
                "messages": [{"id": "a", "role": "assistant", "text": "Original"}],
            }
            archive.put("chatgpt/default", "conversation", "source", source)
            requests, reads = [], []

            def branch_chat(cid, mid):
                return Conversation(
                    "preview",
                    "Branch",
                    (MessageData("a", "assistant", (Content("text", "Original"),)),),
                    metadata={"pending_branch": {"conversation_id": cid, "message_id": mid}},
                )

            async def stream(request):
                requests.append(request)
                yield ConversationBound("persisted")
                yield TextReplacement("New answer", "final")
                yield ResponseComplete()

            def get_chat(cid):
                reads.append(cid)
                if cid != "persisted":
                    raise AssertionError("An uncommitted branch must be read from SQL")
                return Conversation(
                    cid,
                    "Branch",
                    (
                        MessageData("a", "assistant", (Content("text", "Original"),)),
                        MessageData("u", "user", (Content("text", "Continue"),)),
                        MessageData("new", "assistant", (Content("text", "New answer"),)),
                    ),
                )

            provider = accounts.provider("chatgpt/default")
            provider._opened = True
            provider._branch_chat_data = async_fake(branch_chat)
            provider._stream_provider_events = stream
            provider._get_chat_data = async_fake(get_chat)
            accounts._providers["chatgpt/default"] = provider
            record = run_sync(accounts.branch_chat("chatgpt/default", "source", "a"))
            reopened = run_sync(
                accounts.load(record["id"], "chatgpt/default", force=True, window=True)
            )
            self.assertEqual(reopened["messages"][0]["text"], "Original")
            self.assertEqual(reads, [])
            result = run_sync(
                accounts.send(
                    "chatgpt/default",
                    record["id"],
                    "Continue",
                    [],
                    lambda event: None,
                    lambda connection: None,
                )
            )
            self.assertEqual(requests[0].conversation_id, "preview")
            self.assertEqual(
                provider._pending_branches["preview"],
                {"conversation_id": "source", "message_id": "a"},
            )
            self.assertEqual(result["conversation_id"], "@chatgpt/default/persisted")
            self.assertEqual(result["replaced_conversation_id"], "@chatgpt/default/preview")
            self.assertTrue(archive.deleted("chatgpt/default", "conversation", "preview"))
            self.assertEqual(
                archive.get("chatgpt/default", "conversation", "source")["messages"],
                source["messages"],
            )
            self.assertEqual(len(result["history"]["messages"]), 3)

    def test_gemini_branch_is_not_a_local_sidebar_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            api = configured_application(Path(folder))
            self.addCleanup(run_sync, api.runtime.aclose)
            accounts = api.get("accounts")
            key = accounts.add("gemini", "Gemini test")
            archive = accounts.archive()
            archive.put(
                key,
                "conversation",
                "c_source",
                {
                    "title": "Source",
                    "messages": [{"id": "answer", "role": "assistant", "text": "Original"}],
                },
            )
            reads = []

            def branch_chat(conversation_id, message_id):
                return Conversation(
                    "c_branch",
                    "Branch",
                    (MessageData("answer", "assistant", (Content("text", "Original"),)),),
                )

            def get_chat(conversation_id):
                reads.append(conversation_id)
                return Conversation(
                    conversation_id,
                    "Branch",
                    (MessageData("answer", "assistant", (Content("text", "Original"),)),),
                )

            provider = accounts.provider(key)
            provider._opened = True
            provider._branch_chat_data = async_fake(branch_chat)
            provider._get_chat_data = async_fake(get_chat)
            accounts._providers[key] = provider
            branch = run_sync(accounts.branch_chat(key, "c_source", "answer"))
            self.assertFalse(branch.get("pending_local_branch"))
            self.assertEqual(archive.pending_branches(key), [])

            # Ignore a marker left by older behavior and still consult Gemini on reopen.
            archive.mark_pending_branch(key, "c_branch")
            self.assertEqual(accounts._pending_local_branches(key, []), [])

            async def fetch_now(account, kind, remote, fetch, force=False, **options):
                return await fetch()

            with patch.object(accounts, "read_record", side_effect=fetch_now):
                reopened = run_sync(accounts.load(branch["id"], key, force=True, window=True))
            self.assertEqual(reads, ["c_branch"])
            self.assertEqual(reopened["remote_id"], "c_branch")

    def test_retry_without_a_new_prompt_reaches_the_native_action(self):
        with tempfile.TemporaryDirectory() as folder:
            api = configured_application(Path(folder))
            self.addCleanup(run_sync, api.runtime.aclose)
            accounts = api.get("accounts")
            accounts.archive().put(
                "chatgpt/default",
                "conversation",
                "chat",
                {
                    "title": "Chat",
                    "messages": [
                        {"id": "u", "role": "user", "text": "Original"},
                        {"id": "a", "role": "assistant", "text": "Old answer"},
                    ],
                },
            )
            requests = []
            retried = False

            async def stream(request):
                nonlocal retried
                requests.append(request)
                retried = True
                yield ConversationBound("chat")
                yield TextReplacement("Retried", "final")
                yield MessageMetadata("new-a")
                yield ResponseComplete()

            def get_chat(cid):
                if not retried:
                    return Conversation(
                        cid,
                        "Chat",
                        (
                            MessageData(
                                "u", "user", (Content("text", "Original"),), actions=("edit",)
                            ),
                            MessageData(
                                "a",
                                "assistant",
                                (Content("text", "Old answer"),),
                                actions=("retry",),
                            ),
                        ),
                    )
                return Conversation(
                    cid,
                    "Chat",
                    (
                        MessageData("u", "user", (Content("text", "Original"),)),
                        MessageData("new-a", "assistant", (Content("text", "Retried"),)),
                    ),
                )

            provider = accounts.provider("chatgpt/default")
            provider._opened = True
            provider._stream_provider_events = stream
            provider._get_chat_data = async_fake(get_chat)
            accounts._providers["chatgpt/default"] = provider
            result = run_sync(
                accounts.send(
                    "chatgpt/default",
                    "chat",
                    "",
                    [],
                    lambda event: None,
                    lambda connection: None,
                    action="retry",
                    message_id="a",
                )
            )
            self.assertEqual(requests[0].action, MessageAction.RETRY)
            self.assertEqual(requests[0].prompt, "Original")
            self.assertEqual(result["history"]["messages"][-1]["text"], "Retried")


class MessageToolbarTests(unittest.TestCase):
    def test_message_actions_come_from_the_message_and_stale_tab_click_does_not_send(self):
        source = {"id": "a", "role": "assistant", "text": "Answer", "actions": ["retry", "branch"]}
        self.assertEqual(visible_chat_message(source)["actions"], ["retry", "branch"])
        with terminal(initial_messages=[source]) as (view, _):
            view._submit_message_action = Mock()
            old_tab = view.tabs[view.active_tab]["tab_id"]
            old_message = view.messages[0]
            view.new_tab()
            view.message_toolbar_action(old_tab, old_message, "retry")
            view._submit_message_action.assert_not_called()

    def test_retry_keeps_its_user_prompt_and_removes_all_later_turns(self):
        messages = [
            {"id": "user-0", "role": "user", "text": "Earlier prompt"},
            {"id": "answer-0", "role": "assistant", "text": "Earlier answer"},
            {"id": "user-1", "role": "user", "text": "Retry this prompt"},
            {"id": "thought-1", "role": "reasoning", "text": "Old thought"},
            {"id": "answer-1", "role": "assistant", "text": "Old answer"},
            {"id": "user-2", "role": "user", "text": "Later prompt"},
            {"id": "answer-2", "role": "assistant", "text": "Later answer"},
        ]
        with terminal(initial_messages=messages) as (view, _):
            tab = view.tabs[view.active_tab]
            target = view.messages[4]
            with patch.object(view, "_start_send") as worker:
                view._submit_message_action(tab, target, "retry", "Retry this prompt")

            submitted = worker.call_args.kwargs["args"][3]
            self.assertEqual(
                [message.get("id") for message in submitted[:-1]],
                ["user-0", "answer-0", "user-1"],
            )
            self.assertEqual(submitted[-1]["role"], "assistant")
            self.assertTrue(submitted[-1]["local_pending"])
            self.assertEqual(
                [message.get("id") for message in view.messages[:-1]],
                ["user-0", "answer-0", "user-1"],
            )
            worker.assert_called_once()

    def test_conversation_copy_reads_all_sql_pages_and_runs_in_background(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        archive = Archive(SQLiteRepository(root / "archive.sqlite3"), Files(root / "files"))
        self.addCleanup(partial(run_sync, archive.aclose))
        key, conversation_id = "chatgpt/default", "@chatgpt/default/chat"
        archived = [
            {
                "id": f"m{index}",
                "role": "user" if index % 2 == 0 else "assistant",
                "text": f"Archived {index}",
            }
            for index in range(501)
        ]
        archived.insert(
            250,
            {
                "id": "internal",
                "role": "assistant",
                "channel": "analysis",
                "text": "Private reasoning",
            },
        )
        archive.put(key, "conversation", "chat", {"title": "Test chat", "messages": archived})

        pending, form, copied = {}, {}, []
        with terminal(initial_messages=[{"id": "m500", "role": "user", "text": "Live update"}]) as (
            view,
            _,
        ):
            tab = view.tabs[view.active_tab]
            tab.update(conversation_id=conversation_id, account_key=key, title="Test chat")
            view.account_service = SimpleNamespace(archive=lambda: archive)
            view.forms.open = lambda title, fields, submit, **kwargs: form.update(
                title=title, fields=fields, submit=submit
            )
            view._read_in_background = lambda read, success, failure, **kwargs: pending.update(
                read=read, success=success, failure=failure
            )
            before_jobs = view.background_jobs

            view._open_conversation_export("copy_conversation")
            self.assertEqual([value for value, _ in form["fields"][0][3]], ["text", "json"])
            form["submit"]({"format": "json"})()
            self.assertEqual(view.background_jobs, before_jobs)
            self.assertIn("Preparing conversation copy", view.status)

            with patch(
                "tui.chat.messages.clipboard.copy_text",
                side_effect=lambda text: copied.append(text) or True,
            ):
                result = pending["read"]()
                pending["success"](result)

        exported = json.loads(copied[0])
        self.assertEqual(len(exported["messages"]), 501)
        self.assertEqual(exported["messages"][-1], {"role": "user", "text": "Live update"})
        self.assertNotIn("Private reasoning", copied[0])

    def test_plain_text_export_separates_roles_without_changing_markdown(self):
        messages = [
            {"role": "user", "text": "# User heading\n\n## Context"},
            {"role": "assistant", "text": "# Assistant\n\n## Thinking\n\n## Answer"},
        ]
        with terminal() as (view, _):
            exported = "".join(view._conversation_export_chunks("Research", messages, "text"))

        self.assertTrue(exported.startswith("╭─ Research ─╮"))
        self.assertIn("━━━━━━━━━━━━ 01 · USER ━━━━━━━━━━━━\n\n# User heading", exported)
        self.assertIn(
            "━━━━━━━━━━━━ 02 · ASSISTANT ━━━━━━━━━━━━\n\n# Assistant\n\n## Thinking\n\n## Answer",
            exported,
        )

    def test_branch_is_added_to_sidebar_only_after_the_provider_lists_it(self):
        with terminal() as (view, _):
            key = "gemini/default"
            conversation_id = "@gemini/default/c_branch"
            page = {"items": []}
            service = SimpleNamespace(
                list_chats=Mock(return_value=page),
                callbacks=Mock(return_value={}),
            )
            view.account_service = service
            view.account_key = key
            view.sidebar_items = []

            view._read_in_background = immediate

            view._confirm_branch_listing({"account_key": key, "project": {}}, conversation_id)
            self.assertEqual(view.sidebar_items, [])

            page["items"].append(
                {"id": conversation_id, "remote_id": "c_branch", "title": "Listed by Gemini"}
            )
            view._confirm_branch_listing({"account_key": key, "project": {}}, conversation_id)
            self.assertEqual([item["id"] for item in view.sidebar_items], [conversation_id])
            service.list_chats.assert_called_with(
                selected={"gemini"}, force=True, account_keys={key}
            )

    def test_project_branch_confirmation_uses_the_provider_project_list(self):
        with terminal() as (view, _):
            key = "gemini/default"
            project_id = "@gemini/default/g-p-notebook"
            conversation_id = "@gemini/default/c_branch"
            project_list = Mock(
                return_value={
                    "items": [
                        {
                            "id": conversation_id,
                            "remote_id": "c_branch",
                            "title": "Listed in Gemini notebook",
                        }
                    ]
                }
            )
            service = SimpleNamespace(
                list_chats=Mock(),
                callbacks=Mock(return_value={"list_project_chats_callback": project_list}),
            )
            view.account_service = service
            view.account_key = key
            view.sidebar_items = []

            view._read_in_background = immediate
            view._confirm_branch_listing(
                {"account_key": key, "project": {"id": project_id}}, conversation_id
            )

            project_list.assert_called_once_with(project_id)
            service.list_chats.assert_not_called()
            self.assertEqual([item["id"] for item in view.sidebar_items], [conversation_id])

    def test_retry_failure_restores_original_history_and_leaves_other_tab_untouched(self):
        with terminal(
            initial_messages=[
                {"id": "u", "role": "user", "text": "Prompt"},
                {"id": "a", "role": "assistant", "text": "Original"},
            ]
        ) as (view, _):
            target = view.tabs[0]
            original = list(view.messages)
            pending = [original[0], {"role": "assistant", "text": ""}]
            view.new_tab()
            other = view.tabs[view.active_tab]
            other["messages"] = [{"role": "user", "text": "Other chat"}]
            view._dispatch_ui = lambda callback: callback()
            target.update(messages=pending, busy=True)
            run_sync(
                view.run_send(
                    "",
                    [],
                    0,
                    pending,
                    "chat",
                    "model",
                    None,
                    target_tab=target,
                    send_callback=Mock(side_effect=RuntimeError("provider refused")),
                    message_action="retry",
                    message_id="a",
                    rollback=(original, None),
                )
            )
            self.assertEqual(target["messages"], original)
            self.assertEqual(other["messages"][0]["text"], "Other chat")
            self.assertFalse(target["busy"])

    def test_duplicate_split_view_cannot_mutate_a_conversation_while_it_is_streaming(self):
        source = {"id": "a", "role": "assistant", "text": "Answer", "actions": ["retry"]}
        with terminal(initial_messages=[source]) as (view, _):
            tab = view.tabs[0]
            tab.update(account_key="chatgpt/default", conversation_id="chat")
            view.account_service = SimpleNamespace()
            view.background_tabs.append(dict(conversation_id="chat", busy=True))
            view._submit_message_action = Mock()
            view.message_toolbar_action(tab["tab_id"], view.messages[0], "retry")
            view._submit_message_action.assert_not_called()
            self.assertIn("finish", view.status)

    def test_file_citations_render_without_a_fabricated_link_or_network_request(self):
        message = {
            "id": "answer",
            "role": "assistant",
            "text": "From your file",
            "metadata": {"sources": [{"title": "notes.pdf", "file_id": "file-ref"}]},
        }
        with terminal(initial_messages=[message]) as (view, _):
            self.assertEqual(view.messages[0]["role"], "assistant")
            self.assertEqual(
                view.messages[0]["_thinking_sources"],
                ({"title": "notes.pdf", "file_id": "file-ref"},),
            )
            self.assertNotIn("](", view.messages[0]["text"])
            self.assertEqual(view.messages[0]["text"], "From your file")

    def test_published_sources_stay_with_the_answer_after_repeated_presentation(self):
        raw = [
            {"id": "think", "role": "reasoning", "text": "Published summary"},
            {
                "id": "answer",
                "role": "assistant",
                "text": "Answer",
                "metadata": {
                    "model": "model-a",
                    "effort": "high",
                    "sources": [{"title": "Reference", "url": "https://example.com/source"}],
                },
            },
        ]
        first = visible_chat_messages(raw)
        second = visible_chat_messages(first)
        self.assertEqual(first, second)
        self.assertEqual([x["role"] for x in second], ["reasoning", "assistant"])
        self.assertEqual(second[0]["text"], "Published summary")
        self.assertNotIn("_thinking_sources", second[0])
        self.assertEqual(
            second[1]["_thinking_sources"],
            ({"title": "Reference", "url": "https://example.com/source"},),
        )
        self.assertEqual(
            second[-1]["_response_settings"], (("Model", "model-a"), ("Effort", "high"))
        )

    def test_assistant_toolbar_opens_sources_after_other_left_actions(self):
        message = {
            "id": "answer",
            "role": "assistant",
            "text": "Answer",
            "metadata": {"sources": [{"title": "Reference", "url": "https://example.com/source"}]},
            "actions": ["retry", "branch"],
        }
        with terminal(initial_messages=[message]) as (view, _):
            from tui.widgets import TranscriptControl

            fragments = TranscriptControl(view)._message_toolbar(0, 100)
            labels = [
                text for style, text, *_ in fragments if style == "class:message.toolbar.action"
            ]
            self.assertEqual(len(labels), 4)
            self.assertIn("↗", labels[-1])

            raw_answer = dict(message)
            view.tabs[0]["messages"][0] = raw_answer
            view.messages = view.tabs[0]["messages"]
            view.forms.open = AsyncMock()
            open_link_list = view.forms.open_link_list
            captured = {}

            def show_sources(title, items):
                captured.update(title=title, items=items)
                open_link_list(title, items)

            view.forms.open_link_list = show_sources
            view.open_message_link = Mock()
            view.message_toolbar_action(view.tabs[0]["tab_id"], raw_answer, "sources")

            self.assertTrue(view.forms.visible)
            self.assertEqual(captured["title"], view.tr("Used sources"))
            self.assertIn("example.com", captured["items"][0]["url"])
            view.forms.open.assert_not_called()
            with patch("tui.markdown.open_link") as open_link:
                captured["items"][0]["callback"]()
            open_link.assert_called_once_with("https://example.com/source")
            view.open_message_link.assert_not_called()

    def test_assistant_toolbar_opens_artifacts_and_saves_inline_content(self):
        from webaiprovider.resources.response.artifact import Artifact
        from webaiprovider.resources.response.source import Source

        from accounts.history import _artifact_dict, _source_dict

        art_text = Artifact(
            id="rep-1",
            kind="report",
            name="report.md",
            mime_type="text/markdown",
            content="# Deep Research\nDone.",
        )
        art_bin = Artifact(
            id="img-1",
            kind="image",
            name="img.png",
            mime_type="image/png",
            content=b"\x89PNG\r\n\x1a\n",
        )
        self.assertEqual(_artifact_dict(art_text)["content"], "# Deep Research\nDone.")
        self.assertIn("content_b64", _artifact_dict(art_bin))
        src = Source(id="s1", url="https://example.com", title="Ex", cited=True)
        self.assertTrue(_source_dict(src)["cited"])

        message = {
            "id": "answer-art",
            "role": "assistant",
            "text": "",
            "metadata": {"files": [_artifact_dict(art_text)]},
            "actions": ["copy"],
        }
        with terminal(initial_messages=[message]) as (view, _):
            from tui.widgets import TranscriptControl

            fragments = TranscriptControl(view)._message_toolbar(0, 100)
            labels = [
                text for style, text, *_ in fragments if style == "class:message.toolbar.action"
            ]
            self.assertTrue(any("❖" in label for label in labels))

            captured = {}
            open_link_list = view.forms.open_link_list

            def show_artifacts(title, items):
                captured.update(title=title, items=items)
                open_link_list(title, items)

            view.forms.open_link_list = show_artifacts
            view.account_service = Mock()
            view.account_service.save_artifact.return_value = {"path": "/tmp/report.md"}
            view._read_in_background = lambda fn, ok, err, **kw: ok(fn())

            view.message_toolbar_action(view.tabs[0]["tab_id"], view.messages[0], "artifacts")
            self.assertTrue(view.forms.visible)
            self.assertEqual(captured["title"], view.tr("Generated artifacts"))
            self.assertEqual(captured["items"][0]["title"], "report.md")
            captured["items"][0]["callback"]()
            view.account_service.save_artifact.assert_called_once()
            args = view.account_service.save_artifact.call_args[0]
            self.assertEqual(args[3], "report.md")
            self.assertEqual(args[4], b"# Deep Research\nDone.")

    def test_artifact_items_deduplicates_id_and_url_across_metadata_and_extracted_files(self):
        from tui.markdown import artifact_items

        gemini_msg = {
            "role": "assistant",
            "text": "Here is your file.",
            "metadata": {
                "files": [
                    {
                        "id": "code-generated-file-1",
                        "kind": "file",
                        "name": "game.py",
                        "media_type": "text/x-python-script",
                        "remote_url": "https://contribution.usercontent.google.com/download?c=1",
                    }
                ]
            },
        }
        chatgpt_msg = {
            "role": "assistant",
            "text": "",
            "metadata": {
                "files": [
                    {
                        "id": "file_abc",
                        "kind": "image",
                        "name": "file_abc.png",
                        "media_type": "image/png",
                        "size_bytes": 1234,
                        "remote_url": "sediment://file_abc",
                    }
                ]
            },
        }
        self.assertEqual(len(artifact_items(gemini_msg)), 1)
        self.assertEqual(artifact_items(gemini_msg)[0]["id"], "code-generated-file-1")
        self.assertEqual(len(artifact_items(chatgpt_msg)), 1)
        self.assertEqual(artifact_items(chatgpt_msg)[0]["id"], "file_abc")

    def test_deleted_chat_tabs_are_removed_without_creating_a_new_chat(self):
        with terminal() as (view, _):
            template = view.tabs[0]

            def tab(chat_id):
                value = dict(template)
                value.update(
                    tab_id=chat_id,
                    conversation_id=chat_id,
                    title=chat_id,
                    messages=[{"id": chat_id, "role": "assistant", "text": chat_id}],
                    project={},
                    busy=False,
                    loading=False,
                )
                return value

            view.tabs = [tab("previous"), tab("deleted"), tab("next")]
            view.active_tab = 1
            view._restore_active_tab(focus=False)
            view.remove_deleted_conversation_tabs({"deleted"})

            self.assertEqual([item["conversation_id"] for item in view.tabs], ["previous", "next"])
            self.assertEqual(view.tabs[view.active_tab]["conversation_id"], "previous")

            view.tabs = [tab("left"), tab("inactive-delete"), tab("active")]
            view.active_tab = 2
            view._restore_active_tab(focus=False)
            view.remove_deleted_conversation_tabs({"inactive-delete"})
            self.assertEqual(view.tabs[view.active_tab]["conversation_id"], "active")
            self.assertEqual([item["conversation_id"] for item in view.tabs], ["left", "active"])

            view.tabs = [tab("last")]
            view.active_tab = 0
            view.tabs[0]["busy"] = True
            view._restore_active_tab(focus=False)
            view.remove_deleted_conversation_tabs({"last"})
            self.assertTrue(view.tabs[0]["empty_workspace"])
            self.assertFalse(view.background_tabs)
            self.assertIsNone(view.tabs[0]["conversation_id"])
            self.assertEqual(view.tabs[0]["title"], "")
            self.assertNotIn(
                "New conversation", "".join(fragment[1] for fragment in view.render_tabs())
            )

            view.new_tab()
            self.assertFalse(view.tabs[0]["empty_workspace"])
            self.assertEqual(view.tabs[0]["title"], view.tr("New conversation"))

    def test_open_existing_chat_after_deleting_last_tab_restores_visible_tab(self):
        with terminal() as (view, _):
            view.conversation_id = "deleted"
            view._save_active_tab()
            view.remove_deleted_conversation_tabs({"deleted"})
            view.load_conversation = Mock(
                return_value={
                    "title": "Saved conversation",
                    "messages": [{"id": "answer", "role": "assistant", "text": "Hello"}],
                }
            )
            view._dispatch_ui = lambda callback: callback()
            with patch.object(view._reads, "submit", side_effect=inline):
                view.resume_conversation("saved")

            self.assertEqual(view.conversation_id, "saved")
            self.assertEqual(view.messages[0]["text"], "Hello")
            self.assertEqual(view.tabs[view.active_tab]["title"], "Saved conversation")
            self.assertFalse(view.tabs[view.active_tab]["empty_workspace"])

    def test_sources_without_a_thinking_message_stay_on_the_answer_toolbar(self):
        from tui.widgets import TranscriptControl

        visible = visible_chat_messages(
            [
                {
                    "id": "answer",
                    "role": "assistant",
                    "text": "Answer",
                    "metadata": {"sources": [{"title": "Reference", "url": "https://example.com"}]},
                }
            ]
        )
        self.assertEqual([message["role"] for message in visible], ["assistant"])
        with terminal(initial_messages=visible) as (view, _):
            view.render_transcript()
            control = TranscriptControl(view)
            content = control.create_content(80, 20)
            toolbar_row = view.message_ranges[0][1] - 2
            self.assertTrue(
                any("Sources" in fragment[1] for fragment in content.get_line(toolbar_row))
            )

    def test_completion_metadata_adds_sources_and_file_to_the_owning_answer_once(self):
        from tui.chat.stream import _SendStream

        with terminal(initial_messages=[{"id": "draft", "role": "assistant", "text": "Done"}]) as (
            view,
            _,
        ):
            stream = _SendStream(view, view.tabs[0], view.messages)
            stream._schedule_refresh = Mock()
            event = {
                "type": "metadata",
                "message_id": "answer",
                "model": "model-a",
                "sources": [{"title": "Source", "url": "https://example.com"}],
                "files": [
                    {"url": "sandbox:/mnt/data/result.csv", "name": "result.csv", "size_bytes": 42}
                ],
            }
            stream.on_event(event)
            stream.on_event(event)
            self.assertEqual(len(view.messages), 1)
            self.assertEqual(view.messages[0]["_thinking_sources"], tuple(event["sources"]))
            self.assertEqual(view.messages[0]["text"].count("↓"), 1)
            self.assertEqual(view.messages[0]["_body_length"], len("Done"))

    def test_first_assistant_text_is_timed_at_the_ui_after_render_hook(self):
        from tui.chat.stream import _SendStream

        with terminal() as (view, _):
            view.messages = [{"role": "assistant", "text": ""}]
            view.tabs[0]["messages"] = view.messages
            timing = SendTiming()
            stream = _SendStream(view, view.tabs[0], view.messages, timing=timing)
            stream.on_event(
                {
                    "type": "delta",
                    "text": "First visible text",
                    "channel": "final",
                    "message_id": "answer",
                }
            )

            self.assertTrue(stream._after_render_registered)
            stream._after_first_text_render(view.app)
            durations, _counts = timing.snapshot()

            self.assertIn("button_to_first_ui_frame_ms", durations)
            self.assertIn("first_sse_text_to_ui_frame_ms", durations)
            self.assertEqual(view.messages[-1]["text"], "First visible text")

    def test_unrendered_timing_callback_is_removed_when_stream_finishes(self):
        from tui.chat.stream import _SendStream

        with terminal() as (view, _):

            class CallbackEvent:
                def __init__(self):
                    self.callbacks = []

                def __iadd__(self, callback):
                    self.callbacks.append(callback)
                    return self

                def __isub__(self, callback):
                    self.callbacks.remove(callback)
                    return self

            after_render = CallbackEvent()
            view.app.after_render = after_render
            view.messages = [{"role": "assistant", "text": ""}]
            view.tabs[0]["messages"] = view.messages
            stream = _SendStream(view, view.tabs[0], view.messages, timing=SendTiming())
            stream.on_event(
                {"type": "delta", "text": "Answer", "channel": "final", "message_id": "answer"}
            )
            view.new_tab()

            stream._after_first_text_render(view.app)
            self.assertTrue(stream._after_render_registered)
            self.assertIn(stream._after_first_text_render, after_render.callbacks)

            stream.cleanup_after_render()

            self.assertFalse(stream._after_render_registered)
            self.assertNotIn(stream._after_first_text_render, after_render.callbacks)

    def test_file_card_retains_metadata_and_starts_the_download_manager(self):
        message = {
            "id": "answer",
            "role": "assistant",
            "text": "Your file",
            "metadata": {
                "files": [
                    {
                        "name": "result.html",
                        "download_url": "https://example.com/result",
                        "media_type": "text/html",
                        "size_bytes": 1024,
                    }
                ]
            },
        }
        with terminal(initial_messages=[message]) as (view, _):
            view.conversation_id = "chat"
            view.account_service = SimpleNamespace(
                download=Mock(return_value={"kind": "file", "path": "/downloads/result.html"})
            )
            view._read_in_background = lambda read, done, failed, **kw: done(read())
            text, _ = view.renderer.transcript(view.messages, 80)
            fragments = transcript_fragments(text)
            target = next(
                span[2].url
                for span in fragments
                if len(span) > 2 and getattr(span[2], "url", "").startswith("siope-file:")
            )
            self.assertTrue(any(span[0] == "class:message.file" for span in fragments))
            view.open_message_link(target, 0)
            call = view.account_service.download.call_args
            self.assertEqual(call.args[1:4], ("https://example.com/result", "chat", "answer"))
            self.assertTrue(call.kwargs["force_download"])
            self.assertEqual(view.messages[0]["_body_length"], len("Your file"))
