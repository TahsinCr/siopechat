"""Attachment preflight and provider policy boundaries."""

import tempfile
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from webaiprovider.resources.message.attachment import policy_for

from tests.async_support import run_sync
from tui.attachments import AttachmentPicker


class AttachmentPolicyTests(unittest.TestCase):
    def test_preflight_keeps_earliest_eligible_files_and_trims_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first, second, third, unsupported = (
                root / "a.txt",
                root / "b.txt",
                root / "c.txt",
                root / "d.bin",
            )
            first.write_bytes(b"1234")
            second.write_bytes(b"12345")
            third.write_bytes(b"x")
            unsupported.write_bytes(b"x")
            view = SimpleNamespace(
                pending_attachments=[],
                tr=lambda value: value,
            )
            picker = AttachmentPicker(view)
            accepted, rejected = picker._prepare(
                "\n".join(map(str, (first, second, third, unsupported))),
                {
                    "max_files": 2,
                    "max_bytes": 5,
                    "max_total_bytes": 5,
                    "allowed_extensions": (".txt",),
                },
            )
            self.assertEqual([item["name"] for item in accepted], ["a.txt"])
            reasons = " ".join(reason for _, reason in rejected)
            self.assertIn("toplam boyut sınırı", reasons)
            self.assertIn("biçimi desteklemiyor", reasons)

    def test_native_file_chooser_is_scheduled_off_the_ui_callback(self):
        callbacks = {}
        editor = SimpleNamespace(text="/already/selected.txt")
        view = SimpleNamespace(
            forms=SimpleNamespace(fields={"files": editor}),
            tr=lambda value: value,
            app=SimpleNamespace(invalidate=Mock()),
            _read_in_background=lambda read, success, failure, **kwargs: callbacks.update(
                read=read, success=success, failure=failure
            ),
        )
        picker = AttachmentPicker(view)

        with patch("tui.file_selection.choose_files", return_value=["/tmp/new.txt"]) as choose:
            picker._choose_files_into((".txt",))
            choose.assert_not_called()
            self.assertEqual(editor.text, "/already/selected.txt")
            selected = callbacks["read"]()
            callbacks["success"](selected)
            choose.assert_called_once_with("Dosya seç", (".txt",), multiple=True)
        self.assertEqual(editor.text, "/already/selected.txt\n/tmp/new.txt")

    def test_file_preflight_runs_in_background_and_opens_review_afterward(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "notes.txt"
            path.write_text("notes", encoding="utf-8")
            callbacks = {}
            view = SimpleNamespace(
                pending_attachments=[],
                background_jobs=0,
                attachment_preflight=False,
                status="",
                tr=lambda value: value,
                app=SimpleNamespace(invalidate=Mock()),
                forms=SimpleNamespace(open=Mock(), error=""),
                _read_in_background=lambda read, success, failure, **kwargs: callbacks.update(
                    read=read, success=success, failure=failure, options=kwargs
                ),
            )
            picker = AttachmentPicker(view)
            policy = {"max_files": 3, "max_bytes": 1024}

            with patch.object(picker, "_prepare", wraps=picker._prepare) as prepare:
                picker._review(str(path), policy)
                prepare.assert_not_called()
                self.assertTrue(view.attachment_preflight)
                self.assertEqual(view.background_jobs, 1)
                self.assertEqual(callbacks["options"], {"session_bound": False})

                result = callbacks["read"]()
                prepare.assert_called_once()
                callbacks["success"](result)

            self.assertFalse(view.attachment_preflight)
            self.assertEqual(view.background_jobs, 0)
            view.forms.open.assert_called_once()

    def test_rejected_file_preflight_keeps_the_path_in_the_edit_form(self):
        callbacks = {}
        missing = "/tmp/siopechat-file-that-does-not-exist.txt"
        forms = SimpleNamespace(open=Mock(), error="")
        view = SimpleNamespace(
            pending_attachments=[],
            background_jobs=0,
            attachment_preflight=False,
            status="",
            tr=lambda value: value,
            app=SimpleNamespace(invalidate=Mock()),
            forms=forms,
            _read_in_background=lambda read, success, failure, **kwargs: callbacks.update(
                read=read, success=success, failure=failure
            ),
        )
        picker = AttachmentPicker(view)

        picker._review(missing, {"max_files": 1, "max_bytes": 1024})
        callbacks["success"](callbacks["read"]())

        forms.open.assert_called_once()
        self.assertIn(missing, str(forms.open.call_args))
        self.assertIn("dosya bulunamadı", forms.error)

    def test_video_uses_its_provider_specific_ceiling(self):
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "clip.mp4"
            video.write_bytes(b"video")
            picker = AttachmentPicker(SimpleNamespace(pending_attachments=[], tr=lambda x: x))
            accepted, rejected = picker._prepare(
                str(video), {"max_files": 10, "max_bytes": 1, "max_video_bytes": 10}
            )
            self.assertEqual(len(accepted), 1)
            self.assertEqual(rejected, [])

    def test_count_limit_keeps_earlier_choices_and_drops_the_tail(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / f"{index}.txt" for index in range(3)]
            for path in paths:
                path.write_text(path.stem, encoding="utf-8")
            view = SimpleNamespace(pending_attachments=[], tr=lambda value: value)
            accepted, rejected = AttachmentPicker(view)._prepare(
                "\n".join(map(str, paths)), {"max_files": 2, "max_bytes": 100}
            )
        self.assertEqual([item["name"] for item in accepted], ["0.txt", "1.txt"])
        self.assertEqual(rejected, [("2.txt", "dosya sayısı sınırı · sondaki dosya çıkarıldı")])

    def test_chatgpt_preflight_applies_image_and_spreadsheet_caps(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "large.png"
            table = Path(folder) / "large.csv"
            image.touch()
            table.touch()
            with image.open("wb") as stream:
                stream.truncate(20 * 1024 * 1024 + 1)
            with table.open("wb") as stream:
                stream.truncate(50 * 1024 * 1024 + 1)
            view = SimpleNamespace(pending_attachments=[], tr=lambda value: value)
            accepted, rejected = AttachmentPicker(view)._prepare(
                f"{image}\n{table}", policy_for("chatgpt").as_dict()
            )
        self.assertEqual(accepted, [])
        self.assertEqual([name for name, _ in rejected], ["large.png", "large.csv"])

    def test_existing_queue_paths_are_not_uploaded_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "keep.txt"
            path.write_text("content", encoding="utf-8")
            view = SimpleNamespace(
                pending_attachments=[{"path": str(path), "name": "keep.txt", "size_bytes": 7}],
                tr=lambda value: value,
            )
            accepted, rejected = AttachmentPicker(view)._prepare(
                str(path), {"max_files": 10, "max_bytes": 100}
            )
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, [])

    def test_foreign_ineligible_queue_items_do_not_block_compatible_additions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "new.txt"
            path.write_text("content", encoding="utf-8")
            view = SimpleNamespace(
                pending_attachments=[
                    {"path": "/tmp/other.bin", "name": "other.bin", "size_bytes": 5}
                ],
                tr=lambda value: value,
            )
            accepted, rejected = AttachmentPicker(view)._prepare(
                str(path),
                {"max_files": 1, "max_bytes": 100, "allowed_extensions": (".txt",)},
            )
        self.assertEqual([item["name"] for item in accepted], ["new.txt"])
        self.assertEqual(rejected, [])

    def test_attachment_queue_survives_tab_changes_during_picker_work(self):
        from tests import tui_support as interaction

        with interaction.terminal() as (view, _):
            view.pending_attachments = [
                {"queue_id": "queued", "name": "keep.txt", "source_tab_id": "source"}
            ]
            view.tabs[0]["tab_id"] = "source"
            view.uploading_image = True
            view.new_tab()
            view.switch_tab(-1)
            self.assertEqual([item["name"] for item in view.pending_attachments], ["keep.txt"])
            self.assertEqual(len(view.tabs), 2)

    def test_clear_all_does_not_remove_files_during_send_or_upload(self):
        attachment = {"queue_id": "queued", "name": "keep.txt"}
        for in_flight, uploading in ((True, False), (False, True)):
            view = SimpleNamespace(
                pending_attachments=[attachment],
                _attachments_in_flight=in_flight,
                uploading_image=uploading,
                status="",
                tr=lambda value: value,
                app=SimpleNamespace(invalidate=Mock()),
                _release_staged_attachments=Mock(),
            )
            AttachmentPicker(view)._clear_pending({})
            self.assertEqual(view.pending_attachments, [attachment])
            view._release_staged_attachments.assert_not_called()
            view.app.invalidate.assert_called_once()

    def test_send_from_another_tab_keeps_attachments_with_their_owner(self):
        from tests import tui_support as interaction

        with interaction.terminal() as (view, _):
            attachment = {
                "queue_id": "queued",
                "name": "keep.txt",
                "source_account_key": "chatgpt/default",
                "source_tab_id": "source",
            }
            view.pending_attachments = [attachment]
            view.tabs[0]["tab_id"] = "source"
            view.new_tab()
            target = view.tabs[1]
            source = view.tabs[0]
            target["busy"] = True
            view.busy = True
            self.assertEqual(view.pending_attachments, [])
            self.assertEqual(source["pending_attachments"], [attachment])
            sent = {}
            view._dispatch_ui = lambda callback: callback()

            def send(_conversation, _prompt, attachments, *_args, **_kwargs):
                sent["attachments"] = attachments
                return {
                    "sent_attachment_ids": ["queued"],
                    "conversation": {"title": "Second chat", "messages": []},
                }

            run_sync(
                view.run_send(
                    "hello",
                    [],
                    1,
                    target["messages"],
                    None,
                    "model",
                    None,
                    send_callback=send,
                    target_tab=target,
                )
            )
            self.assertEqual(sent["attachments"], [])
            self.assertEqual(view.pending_attachments, [])
            self.assertEqual(source["pending_attachments"], [attachment])

    def test_close_all_tabs_releases_each_tabs_staged_attachments(self):
        from tests import tui_support as interaction

        with interaction.terminal() as (view, _):
            first = {"queue_id": "first", "name": "first.txt"}
            second = {"queue_id": "second", "name": "second.txt"}
            view.pending_attachments = [first]
            view.new_tab()
            view.pending_attachments.append(second)
            released = []
            view._release_staged_attachments = released.extend

            view.close_all_tabs()

            self.assertCountEqual(released, [first, second])
            self.assertEqual(view.pending_attachments, [])

    def test_logout_releases_only_attachments_from_the_logged_out_account(self):
        from tests import tui_support as interaction

        with interaction.terminal() as (view, _):
            current_key = view.account_key
            other_key = "claude/other"
            first = {"queue_id": "current", "name": "current.txt"}
            second = {"queue_id": "other", "name": "other.txt"}
            view.tabs[0]["account_key"] = current_key
            view.pending_attachments = [first]
            view.new_tab()
            retained = view.tabs[1]
            retained["account_key"] = other_key
            view.account_key = other_key
            retained["pending_attachments"].append(second)
            view.switch_tab(-1)
            view.account_key = current_key
            self.assertEqual(view.active_tab, 0)
            self.assertEqual(view.account_key, current_key)
            self.assertEqual(view.tabs[1]["account_key"], other_key)
            view.account_service = object()
            released = []
            view._release_staged_attachments = released.extend

            view.after_logout()

            self.assertEqual(released, [first])
            self.assertEqual(view.tabs[0]["account_key"], other_key)
            self.assertEqual(view.tabs[0]["pending_attachments"], [second])
            self.assertEqual(view.pending_attachments, [])

    def test_destination_account_reuploads_foreign_attachment_ids(self):
        from accounts import Accounts

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "notes.txt"
            path.write_text("hello", encoding="utf-8")
            service = object.__new__(Accounts)
            service.attachment_policy = lambda _key: {
                "max_files": 10,
                "max_bytes": 100,
            }
            service.attach_file = AsyncMock(
                return_value={"id": "destination-file", "name": "notes.txt"}
            )
            attachments, omitted = run_sync(
                service._prepare_attachments,
                "gemini/other",
                [
                    {
                        "id": "source-file",
                        "queue_id": "queued",
                        "source_account_key": "chatgpt/default",
                        "path": str(path),
                        "name": "notes.txt",
                        "size_bytes": 5,
                    }
                ],
            )

        service.attach_file.assert_called_once_with("gemini/other", str(path))
        self.assertEqual(attachments[0]["id"], "destination-file")
        self.assertEqual(attachments[0]["queue_id"], "queued")
        self.assertEqual(attachments[0]["source_account_key"], "gemini/other")
        self.assertEqual(omitted, [])

    def test_claude_conversation_quota_trims_to_the_remote_remaining_count(self):
        from accounts import Accounts

        service = object.__new__(Accounts)
        service._attachment_paths = {}
        service.attachment_policy = lambda _key: policy_for("claude").as_dict()
        provider = SimpleNamespace(conversation_attachment_count=AsyncMock(return_value=19))
        service.open_provider = AsyncMock(return_value=provider)
        service.attach_file = Mock()
        account = "claude/default"
        staged = [
            {
                "id": f"file-{index}",
                "name": f"file-{index}.txt",
                "size_bytes": 5,
                "source_account_key": account,
            }
            for index in range(3)
        ]

        selected, omitted = run_sync(
            service._prepare_attachments,
            account,
            staged,
            conversation_id="conversation",
            cancel_event=Event(),
        )

        provider.conversation_attachment_count.assert_called_once_with("conversation")
        self.assertEqual([item["id"] for item in selected], ["file-0"])
        self.assertEqual([item["id"] for item in omitted], ["file-1", "file-2"])
        service.attach_file.assert_not_called()

    def test_claude_does_not_upload_when_remote_quota_cannot_be_verified(self):
        from accounts import Accounts

        service = object.__new__(Accounts)
        service._attachment_paths = {}
        service.attachment_policy = lambda _key: policy_for("claude").as_dict()
        provider = SimpleNamespace(conversation_attachment_count=AsyncMock(return_value=None))
        service.open_provider = AsyncMock(return_value=provider)
        service.attach_file = AsyncMock(return_value={"id": "uploaded"})
        account = "claude/default"

        with self.assertRaisesRegex(ValueError, "dosya sayısı doğrulanamadı"):
            run_sync(
                service._prepare_attachments,
                account,
                [
                    {
                        "id": "foreign-file",
                        "source_account_key": "chatgpt/default",
                        "path": "/unused/path.txt",
                        "name": "path.txt",
                        "size_bytes": 5,
                    }
                ],
                conversation_id="conversation",
                cancel_event=Event(),
            )

        service.attach_file.assert_not_called()


if __name__ == "__main__":
    unittest.main()
