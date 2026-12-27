"""Comprehensive backend-v2 contract, capability, 24-locale i18n, and completer perf audit tests."""

from __future__ import annotations

import json
import string
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from siopechat_backend import (
    AccountInfo,
    ArtifactRecord,
    BrowserProfileInfo,
    ChatPage,
    ChatSummary,
    EffortOption,
    MessageRecord,
    ModelInfo,
    ProfileError,
    ProjectRecord,
    ScheduleRecord,
    SearchResult,
    SourceRecord,
    TagRecord,
)

from tui.commands.completer import (
    CompletionCache,
    build_at_picker,
    build_slash_picker,
    eligible_models_for_pane,
    sort_models_latest_first,
)
from tui.commands.flags import parse_flags_for_command
from tui.commands.handlers import HANDLERS, execute_command
from tui.commands.handlers.schedule import _parse_when
from tui.commands.registry import (
    COMMAND_BY_NAME,
    COMMANDS,
    available_commands,
    is_valid_command_name,
    match_commands,
    parent_commands,
)
from tui.commands.tags import expand_tags_for_send, revalidate_atoms
from tui.lang import available_locales, detect_system_locale, load_language_checked
from tui.shortcuts import ShortcutManager
from tui.state import PaneState

# Canonical backend v2 capability sets mirroring siopechat-backend/src/backend/src/services/accounts.rs
_V2_BASE_CAPS = (
    "chat",
    "temporary",
    "history",
    "rename",
    "delete",
    "auth",
    "attachments",
    "resources",
    "projects",
    "project_create",
    "project_update",
    "project_delete",
    "models",
    "message_edit",
    "message_retry",
    "web_search",
    "transcribe",
    "temporary_multi_turn",
)
_V2_CAPS_BY_PROVIDER: dict[str, tuple[str, ...]] = {
    "chatgpt": (
        *_V2_BASE_CAPS,
        "project_membership",
        "effort",
        "chat_branch",
        "image_generation",
        "deep_research",
    ),
    "claude": (*_V2_BASE_CAPS, "project_membership", "effort"),
    "gemini": (*_V2_BASE_CAPS, "effort", "chat_branch", "image_generation", "deep_research"),
    "grok": (*_V2_BASE_CAPS, "project_membership", "image_generation"),
}


def _make_stub_app(
    *,
    accounts: tuple[AccountInfo, ...] = (),
    models_by_acc: dict[str, tuple[ModelInfo, ...]] | None = None,
    projects_by_acc: dict[str, tuple[ProjectRecord, ...]] | None = None,
    chats_by_acc: dict[str, tuple[ChatSummary, ...]] | None = None,
    pane: PaneState | None = None,
    backend: object | None = None,
    locale: str = "en",
) -> tuple[SimpleNamespace, list[str]]:
    toasts: list[str] = []
    cache = CompletionCache(ttl=60.0)
    if accounts:
        cache.set_accounts(accounts)
    for k, ms in (models_by_acc or {}).items():
        cache.set_models(k, ms)
    for k, ps in (projects_by_acc or {}).items():
        cache.set_projects(k, ps)
    for k, cs in (chats_by_acc or {}).items():
        cache.set_chats(k, cs)

    focused = pane or PaneState(pane_id="p0", created_seq=1)
    if accounts and not focused.account_key:
        focused.account_key = accounts[0].key
        focused.provider = accounts[0].provider

    cap_map = {a.key: a.capabilities for a in accounts}
    panes = {focused.pane_id: focused}
    workspace = SimpleNamespace(
        focused=focused,
        focused_id=focused.pane_id,
        panes=panes,
        pane_ids=lambda: list(panes.keys()),
    )
    lang, _ = load_language_checked(locale)
    app = SimpleNamespace(
        workspace=workspace,
        completion_cache=cache,
        backend=backend or SimpleNamespace(),
        lang=lang,
        shortcuts=ShortcutManager.from_settings_extra({}),
        composer=SimpleNamespace(accepted_tag_raws=set()),
        streams=SimpleNamespace(
            is_streaming=lambda _cid: False,
            is_pane_streaming=lambda _p: False,
        ),
        capabilities_for=lambda k: cap_map.get(k) if k else None,
        notify_toast=lambda msg, **_kw: toasts.append(str(msg)),
        sync_ui=Mock(),
        schedule_precreate_chat=Mock(),
        cancel_active_stream=AsyncMock(),
        _spawn_bg=lambda coro: coro.close() if hasattr(coro, "close") else None,
        _refresh_accounts_cache=AsyncMock(),
        open_search_results_picker=Mock(),
        date_time_format="24h",
        tui_config=SimpleNamespace(daemon_autostart_prompted=True),
        save_tui_config=Mock(),
        is_headless=True,
        _theme_dirs=(),
        _lang_dirs=(),
    )
    return app, toasts


class CommandsV2ContractAndCapabilityTests(unittest.IsolatedAsyncioTestCase):
    def test_registry_handlers_and_parent_child_graph_integrity(self) -> None:
        reg_names = {c.name for c in COMMANDS}
        self.assertEqual(reg_names, set(HANDLERS.keys()))
        self.assertIn("chat-delete", COMMAND_BY_NAME)
        self.assertEqual(COMMAND_BY_NAME["chat-delete"].required_capability, "delete")
        self.assertIn("projects", COMMAND_BY_NAME["search"].fixed_args)
        for cmd in COMMANDS:
            for child in cmd.children:
                self.assertIn(child, COMMAND_BY_NAME)
                self.assertEqual(COMMAND_BY_NAME[child].parent, cmd.name)
            if cmd.parent is not None:
                self.assertIn(cmd.parent, COMMAND_BY_NAME)
                self.assertIn(cmd.name, COMMAND_BY_NAME[cmd.parent].children)

    def test_v2_provider_capability_filtering(self) -> None:
        # ChatGPT supports every optional capability
        gpt_names = {c.name for c in available_commands(_V2_CAPS_BY_PROVIDER["chatgpt"])}
        for expected in (
            "chat-delete",
            "chat-rename",
            "chat-move",
            "chat-temp",
            "effort",
            "branch",
            "branch-split",
            "research",
            "project-create",
            "project-files",
        ):
            self.assertIn(expected, gpt_names)

        # Claude lacks chat_branch & deep_research, keeps effort & project_membership
        claude_caps = _V2_CAPS_BY_PROVIDER["claude"]
        claude_names = {c.name for c in available_commands(claude_caps)}
        self.assertIn("effort", claude_names)
        self.assertIn("chat-move", claude_names)
        self.assertNotIn("branch", claude_names)
        self.assertNotIn("branch-split", claude_names)
        self.assertNotIn("research", claude_names)
        self.assertFalse(is_valid_command_name("branch", capabilities=claude_caps))
        self.assertTrue(is_valid_command_name("chat-delete", capabilities=claude_caps))

        # Gemini lacks project_membership, keeps chat_branch & deep_research
        gemini_caps = _V2_CAPS_BY_PROVIDER["gemini"]
        self.assertFalse(is_valid_command_name("chat-move", capabilities=gemini_caps))
        self.assertTrue(is_valid_command_name("branch", capabilities=gemini_caps))
        self.assertTrue(is_valid_command_name("research", capabilities=gemini_caps))

        # Grok lacks effort, chat_branch, deep_research
        grok_caps = _V2_CAPS_BY_PROVIDER["grok"]
        grok_names = {c.name for c in match_commands("", capabilities=grok_caps)}
        self.assertNotIn("effort", grok_names)
        self.assertNotIn("branch", grok_names)
        self.assertNotIn("research", grok_names)
        self.assertIn("chat-move", grok_names)
        self.assertNotIn("effort", {c.name for c in parent_commands(grok_caps)})

    async def test_pane_focus_and_panel_move_completer_no_attribute_error(self) -> None:
        app, _ = _make_stub_app()
        app.workspace.panes["p1"] = PaneState(pane_id="p1", created_seq=2)
        focus_picker = await build_slash_picker(app, "/pane-focus ", len("/pane-focus "))
        self.assertIsNotNone(focus_picker)
        assert focus_picker is not None
        self.assertEqual([o.id for o in focus_picker.items], ["0", "1"])

        move_picker = await build_slash_picker(app, "/panel-move 0 ", len("/panel-move 0 "))
        self.assertIsNotNone(move_picker)
        assert move_picker is not None
        self.assertEqual([o.id for o in move_picker.items], ["0", "1"])

    async def test_search_projects_scope_handler_and_completer(self) -> None:
        hit = SearchResult(kind="project", id="p1", title="Quantum Docs")
        query_mock = AsyncMock(return_value=(hit,))
        app, _ = _make_stub_app(backend=SimpleNamespace(search=SimpleNamespace(query=query_mock)))

        picker = await build_slash_picker(app, "/search quantum ", len("/search quantum "))
        self.assertIsNotNone(picker)
        assert picker is not None
        self.assertIn("projects", [o.id for o in picker.items])

        await execute_command(app, "/search quantum projects")
        query_mock.assert_awaited_once_with("quantum", scope="projects", limit=25)
        app.open_search_results_picker.assert_called_once_with("quantum", (hit,))

    async def test_tool_capability_gating_handler_and_completer(self) -> None:
        claude_acc = AccountInfo(
            key="claude:work",
            provider="claude",
            label="work",
            enabled=True,
            capabilities=_V2_CAPS_BY_PROVIDER["claude"],
        )
        app, toasts = _make_stub_app(accounts=(claude_acc,))

        picker = await build_slash_picker(app, "/tool ", len("/tool "))
        self.assertIsNotNone(picker)
        assert picker is not None
        self.assertEqual([o.id for o in picker.items], ["none", "web"])

        await execute_command(app, "/tool image")
        self.assertIsNone(app.workspace.focused.active_tool)
        self.assertIn("not supported", toasts[-1].lower())

        await execute_command(app, "/tool research")
        self.assertIsNone(app.workspace.focused.active_tool)

        await execute_command(app, "/tool web")
        self.assertEqual(app.workspace.focused.active_tool, "web")

    async def test_auth_login_profile_id_forwarding_and_completion(self) -> None:
        acc = AccountInfo(key="chatgpt:work", provider="chatgpt", label="work", enabled=True)
        auth_login = AsyncMock(return_value=acc)
        profiles = (
            BrowserProfileInfo(
                family="chromium",
                cookie_backend="chrome",
                browser="chrome",
                profile_id="Profile 2",
                profile_name="Work Profile",
                is_default=False,
            ),
        )
        backend = SimpleNamespace(
            accounts=SimpleNamespace(
                auth_login=auth_login,
                list_browser_profiles=AsyncMock(return_value=profiles),
            )
        )
        app, _ = _make_stub_app(backend=backend)

        prof_picker = await build_slash_picker(
            app, "/auth login chatgpt chrome ", len("/auth login chatgpt chrome ")
        )
        self.assertIsNotNone(prof_picker)
        assert prof_picker is not None
        self.assertIn("Profile 2", [o.id for o in prof_picker.items])

        await execute_command(app, "/auth login chatgpt chrome Profile 2")
        auth_login.assert_awaited_once_with("chatgpt", browser="chrome", profile_id="Profile 2")

        auth_login.reset_mock()
        await execute_command(app, "/auth login chatgpt chrome")
        auth_login.assert_awaited_once_with("chatgpt", browser="chrome")

    async def test_profile_error_detail_code_maps_to_localized_guidance(self) -> None:
        from tui.commands.handlers.account import _format_browser_auth_error

        app, _ = _make_stub_app()
        err_dep = SimpleNamespace(detail_code="profile_dependency")
        self.assertEqual(
            _format_browser_auth_error(app, err_dep),
            app.lang.t("auth_browser_not_found"),
        )
        self.assertEqual(
            _format_browser_auth_error(
                app,
                "No supported Chromium browser executable found (set WP_BROWSER_BIN to override)",
            ),
            app.lang.t("auth_browser_not_found"),
        )

    def test_stage_msi_update_verifies_sha256_and_writes_pending_manifest(self) -> None:
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from tui.updater import stage_msi_update_sync

        payload = b"MZ-fake-msi-payload-for-sha256-verification"
        good_sha = hashlib.sha256(payload).hexdigest()

        class _FakeResp:
            def __init__(self, data: bytes) -> None:
                self._buf = data
                self._pos = 0

            def geturl(self) -> str:
                return "https://objects.githubusercontent.com/siopechat-2.6.1-win-x64.msi"

            def read(self, n: int = -1) -> bytes:
                if self._pos >= len(self._buf):
                    return b""
                chunk = self._buf[self._pos : self._pos + n] if n > 0 else self._buf[self._pos :]
                self._pos += len(chunk)
                return chunk

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        with tempfile.TemporaryDirectory() as tmp:
            upd_dir = Path(tmp) / "updates"
            asset = (
                "siopechat-2.6.1-win-x64.msi",
                "https://github.com/TahsinCr/siopechat/releases/download/v2.6.1/siopechat-2.6.1-win-x64.msi",
                good_sha,
            )
            with patch("tui.updater.urllib.request.urlopen", return_value=_FakeResp(payload)):
                staged = stage_msi_update_sync(
                    "2.6.1",
                    updates_dir=upd_dir,
                    install_dir=r"C:\Users\Test\AppData\Local\Programs\SiopeChat",
                    asset_info=asset,
                )
            self.assertTrue(staged.is_file())
            self.assertEqual(staged.read_bytes(), payload)
            self.assertTrue((upd_dir / "apply_update.ps1").is_file())
            pending = json.loads((upd_dir / "pending.json").read_text(encoding="utf-8"))
            self.assertEqual(pending["version"], "2.6.1")
            self.assertEqual(pending["sha256"], good_sha)
            self.assertEqual(pending["msi_path"], str(staged))

            # Mismatched SHA256 must raise and leave zero staged update files
            bad_dir = Path(tmp) / "bad_updates"
            bad_asset = (asset[0], asset[1], "0" * 64)
            with patch("tui.updater.urllib.request.urlopen", return_value=_FakeResp(payload)):
                with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
                    stage_msi_update_sync("2.6.1", updates_dir=bad_dir, asset_info=bad_asset)
            self.assertFalse((bad_dir / "pending.json").exists())
            self.assertFalse((bad_dir / asset[0]).exists())
            self.assertEqual(list(bad_dir.glob("*.tmp")), [])

    async def test_profile_error_detail_code_maps_to_localized_guidance_legacy(self) -> None:
        perm_err = ProfileError("db locked", detail_code="profile_permission")
        dec_err = ProfileError("v20 failed", detail_code="profile_decryption")
        verify_mock = AsyncMock(side_effect=[perm_err, dec_err])
        acc = AccountInfo(key="chatgpt:main", provider="chatgpt", label="main", enabled=True)
        app, toasts = _make_stub_app(
            accounts=(acc,),
            backend=SimpleNamespace(accounts=SimpleNamespace(verify=verify_mock)),
        )
        await execute_command(app, "/account-verify main")
        self.assertEqual(toasts[-1], app.lang.t("auth_profile_locked"))
        await execute_command(app, "/account-verify main")
        self.assertEqual(toasts[-1], app.lang.t("auth_v20_decrypt_failed"))

    async def test_model_member_id_and_effort_validation(self) -> None:
        acc = AccountInfo(
            key="chatgpt:main",
            provider="chatgpt",
            label="main",
            enabled=True,
            capabilities=_V2_CAPS_BY_PROVIDER["chatgpt"],
        )
        models = (
            ModelInfo(id="gpt-5-2", title="GPT-5.2", provider="chatgpt", rank=1),
            ModelInfo(id="gpt-5-2-instant", title="GPT-5.2 Instant", provider="chatgpt", rank=2),
            ModelInfo(
                id="gpt-5-2-thinking",
                title="GPT-5.2 Thinking",
                provider="chatgpt",
                efforts=(
                    EffortOption(id="low", name="Low", rank=0),
                    EffortOption(id="high", name="High", rank=1),
                ),
                default_effort="high",
                rank=3,
            ),
        )
        set_prefs = AsyncMock(return_value=acc)
        app, toasts = _make_stub_app(
            accounts=(acc,),
            models_by_acc={acc.key: models},
            backend=SimpleNamespace(
                accounts=SimpleNamespace(
                    list=AsyncMock(return_value=(acc,)),
                    set_preferences=set_prefs,
                )
            ),
        )
        # Typing a grouped member ID directly resolves to that variant
        await execute_command(app, "/model gpt-5-2-instant")
        self.assertEqual(app.workspace.focused.model, "gpt-5-2-instant")
        self.assertIsNone(app.workspace.focused.effort)

        # Invalid /effort must be rejected and NOT persisted
        set_prefs.reset_mock()
        await execute_command(app, "/effort bogus_level")
        self.assertIn("invalid effort", toasts[-1].lower())
        set_prefs.assert_not_awaited()

        # Valid /effort resolves to grouped member target model + effort
        await execute_command(app, "/effort high")
        self.assertEqual(app.workspace.focused.model, "gpt-5-2-thinking")
        self.assertEqual(app.workspace.focused.effort, "high")
        set_prefs.assert_awaited_once_with(
            acc.key, default_model="gpt-5-2-thinking", default_effort="high"
        )

    async def test_schedule_v2_contracts_card_kind_and_when_parsing(self) -> None:
        # _parse_when converts explicit -t:once with YYYY-MM-DD HH:MM to UTC RFC3339
        kind, expr = _parse_when("once", "2026-12-25 09:30")
        self.assertEqual(kind, "once")
        self.assertTrue(expr.endswith("Z") and "T" in expr)

        acc = AccountInfo(
            key="chatgpt:personal", provider="chatgpt", label="personal", enabled=True
        )
        sched = ScheduleRecord(
            id="s1",
            name="Morning Brief",
            kind="once",
            expr="2026-12-25T09:30:00Z",
            timezone="UTC",
            next_run_at_utc=1_798_191_000.0,
            misfire_policy="skip",
            account_key=acc.key,
            prompt="Summarize",
        )
        create_mock = AsyncMock(return_value=sched)
        update_mock = AsyncMock(return_value=sched)
        list_mock = AsyncMock(return_value=(sched,))
        settings_mock = AsyncMock(return_value=SimpleNamespace(default_misfire_policy="skip"))
        backend = SimpleNamespace(
            schedules=SimpleNamespace(list=list_mock, create=create_mock, update=update_mock),
            settings=SimpleNamespace(get=settings_mock),
        )
        app, _ = _make_stub_app(accounts=(acc,), backend=backend)

        # /schedule renders Markdown with kind="help" and toggles off on second call
        await execute_command(app, "/schedule")
        card = app.workspace.focused.ephemeral_card
        self.assertIsNotNone(card)
        assert card is not None
        self.assertEqual(card.kind, "help")
        self.assertIn("Morning Brief", card.body)
        await execute_command(app, "/schedule")
        self.assertIsNone(app.workspace.focused.ephemeral_card)

        # /schedule-add resolves account label `-a:personal` -> `chatgpt:personal`
        await execute_command(
            app, '/schedule-add "Morning Brief" -t:once -w:"2026-12-25 09:30" -a:personal -pr:"Hi"'
        )
        self.assertEqual(create_mock.call_args.kwargs["account_key"], "chatgpt:personal")
        self.assertEqual(create_mock.call_args.kwargs["kind"], "once")
        self.assertTrue(create_mock.call_args.args[1].endswith("Z"))

        # /schedule-edit with `-t:daily` without `-w:` emits backend kind="cron", never "daily"
        await execute_command(app, '/schedule-edit "Morning Brief" -t:daily -a:personal')
        self.assertEqual(update_mock.call_args.kwargs["kind"], "cron")
        self.assertEqual(update_mock.call_args.kwargs["expr"], "0 9 * * *")
        self.assertEqual(update_mock.call_args.kwargs["account_key"], "chatgpt:personal")

    async def test_schedule_enable_disable_handlers_card_refresh_and_completion(self) -> None:
        from dataclasses import replace as dc_replace

        from tui.commands.completer import build_slash_picker

        acc = AccountInfo(
            key="chatgpt:personal", provider="chatgpt", label="personal", enabled=True
        )
        s_active = ScheduleRecord(
            id="s1",
            name="Morning Brief",
            kind="cron",
            expr="0 9 * * *",
            timezone="UTC",
            next_run_at_utc=1_798_191_000.0,
            misfire_policy="skip",
            enabled=True,
            account_key=acc.key,
            prompt="Summarize",
        )
        s_paused = ScheduleRecord(
            id="s2",
            name="Weekly Digest",
            kind="cron",
            expr="0 10 * * 1",
            timezone="UTC",
            next_run_at_utc=1_798_277_400.0,
            misfire_policy="skip",
            enabled=False,
            account_key=acc.key,
            prompt="Digest",
        )
        store = {"s1": s_active, "s2": s_paused}

        async def _list() -> tuple[ScheduleRecord, ...]:
            return tuple(store.values())

        async def _set_enabled(sid: str, enabled: bool) -> ScheduleRecord:
            store[sid] = dc_replace(store[sid], enabled=enabled)
            return store[sid]

        backend = SimpleNamespace(
            schedules=SimpleNamespace(list=_list, set_enabled=_set_enabled),
            settings=SimpleNamespace(
                get=AsyncMock(return_value=SimpleNamespace(default_misfire_policy="skip"))
            ),
        )
        app, toasts = _make_stub_app(accounts=(acc,), backend=backend)

        # Completion filters: /schedule-disable prefers active, /schedule-enable prefers paused
        p_dis = await build_slash_picker(app, "/schedule-disable ", len("/schedule-disable "))
        self.assertIsNotNone(p_dis)
        assert p_dis is not None
        self.assertEqual([item.label for item in p_dis.items], ["Morning Brief"])

        p_en = await build_slash_picker(app, "/schedule-enable ", len("/schedule-enable "))
        self.assertIsNotNone(p_en)
        assert p_en is not None
        self.assertEqual([item.label for item in p_en.items], ["Weekly Digest"])

        # Open /schedule card, disable active schedule -> card refreshes live to paused
        await execute_command(app, "/schedule")
        await execute_command(app, '/schedule-disable "Morning Brief"')
        self.assertFalse(store["s1"].enabled)
        self.assertIn("Morning Brief", toasts[-1])
        card = app.workspace.focused.ephemeral_card
        self.assertIsNotNone(card)
        assert card is not None
        self.assertIn("## Morning Brief (`paused`)", card.body)

        # Re-enable schedule -> card refreshes live back to active
        await execute_command(app, '/schedule-enable "Morning Brief"')
        self.assertTrue(store["s1"].enabled)
        self.assertIn("Morning Brief", toasts[-1])
        card2 = app.workspace.focused.ephemeral_card
        self.assertIsNotNone(card2)
        assert card2 is not None
        self.assertIn("## Morning Brief (`active`)", card2.body)

        # Missing target emits localized not-found toast
        await execute_command(app, '/schedule-disable "Does Not Exist"')
        self.assertIn("Does Not Exist", toasts[-1])

    async def test_chat_move_none_project_only_switch_and_localized_toast(self) -> None:
        acc = AccountInfo(key="chatgpt:main", provider="chatgpt", label="main", enabled=True)
        wm = ModelInfo(
            id="gpt-5-2-wm",
            title="GPT-5.2 Work",
            provider="chatgpt",
            work_mode=True,
            supports_temporary=False,
            supports_project_only=False,
        )
        normal = ModelInfo(
            id="gpt-5-2-instant",
            title="GPT-5.2 Instant",
            provider="chatgpt",
            supports_temporary=True,
            supports_project_only=True,
        )
        proj = ProjectRecord(
            id="p_iso",
            account_key=acc.key,
            remote_id=None,
            name="Isolated",
            memory_scope="project_only",
        )
        pane = PaneState(
            pane_id="p0",
            created_seq=1,
            account_key=acc.key,
            provider="chatgpt",
            chat_id="c1",
            chat_title="Demo",
            model=wm.id,
        )
        move_mock = AsyncMock(
            side_effect=[
                ChatSummary(
                    id="c1", account_key=acc.key, remote_id=None, title="Demo", project_id="p_iso"
                ),
                ChatSummary(
                    id="c1", account_key=acc.key, remote_id=None, title="Demo", project_id=None
                ),
            ]
        )
        list_chats = AsyncMock(
            return_value=ChatPage(items=(), offset=0, limit=5000, has_more=False)
        )
        backend = SimpleNamespace(chats=SimpleNamespace(move_to_project=move_mock, list=list_chats))
        app, toasts = _make_stub_app(
            accounts=(acc,),
            models_by_acc={acc.key: (wm, normal)},
            projects_by_acc={acc.key: (proj,)},
            pane=pane,
            backend=backend,
        )

        # Moving into project_only switches away from work-mode model with REAL localized toast
        await execute_command(app, "/chat-move Isolated")
        self.assertEqual(pane.model, normal.id)
        self.assertTrue(any("GPT-5.2 Instant" in t and "model_switched" not in t for t in toasts))

        # Moving to `none` unassigns chat from project via project_id=None
        await execute_command(app, "/chat-move none")
        self.assertEqual(move_mock.call_args_list[-1].args, ("c1", None))
        self.assertIsNone(pane.project_id)

    async def test_chat_delete_cancels_stream_and_artifacts_tags_edge_cases(self) -> None:
        acc = AccountInfo(key="chatgpt:main", provider="chatgpt", label="main", enabled=True)
        pane = PaneState(
            pane_id="p0",
            created_seq=1,
            account_key=acc.key,
            provider="chatgpt",
            chat_id="c1",
            streaming=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            spaced = Path(tmp) / "my report.pdf"
            spaced.write_text("pdf", encoding="utf-8")
            pane.pending_attachments.append(spaced)

            backend = SimpleNamespace(
                chats=SimpleNamespace(
                    delete=AsyncMock(),
                    list=AsyncMock(
                        return_value=ChatPage(items=(), offset=0, limit=5000, has_more=False)
                    ),
                ),
                downloads=SimpleNamespace(remove=AsyncMock(return_value=False)),
                tags=SimpleNamespace(
                    set=AsyncMock(return_value=TagRecord(name="brief", value="Short.")),
                    delete=AsyncMock(return_value=False),
                ),
            )
            app, toasts = _make_stub_app(accounts=(acc,), pane=pane, backend=backend)

            # /attach-remove handles filenames with spaces
            await execute_command(app, "/attach-remove my report.pdf")
            self.assertEqual(pane.pending_attachments, [])

            # /download-remove reports not found when backend returns False
            await execute_command(app, "/download-remove dl_missing")
            self.assertIn("not found", toasts[-1].lower())

            # /tag-add strips leading @, /tag-remove reports not found when backend returns False
            await execute_command(app, "/tag-add @brief Short.")
            backend.tags.set.assert_awaited_once_with("brief", "Short.")
            await execute_command(app, "/tag-remove @missing")
            backend.tags.delete.assert_awaited_once_with("missing")
            self.assertIn("not found", toasts[-1].lower())

            # /chat-delete cancels active stream before calling backend.chats.delete
            await execute_command(app, "/chat-delete")
            app.cancel_active_stream.assert_awaited_once_with(pane)
            backend.chats.delete.assert_awaited_once_with("c1")

    async def test_flags_provider_long_name_and_backtick_at_tag_completion(self) -> None:
        parsed = parse_flags_for_command("chat-open", ["--provider:claude", "Hello"])
        self.assertEqual(parsed.get("wp"), "claude")
        self.assertEqual(parsed.positional, ["Hello"])

        acc = AccountInfo(key="chatgpt:main", provider="chatgpt", label="main", enabled=True)
        proj = ProjectRecord(id="p1", account_key=acc.key, remote_id=None, name="Alpha Space")
        app, _ = _make_stub_app(accounts=(acc,), projects_by_acc={acc.key: (proj,)})

        # Backtick-prefixed @project:`Alp must match Alpha Space
        picker = await build_at_picker(app, "@project:`Alp", len("@project:`Alp"))
        self.assertIsNotNone(picker)
        assert picker is not None
        self.assertEqual([o.label for o in picker.items], ["Alpha Space"])

    async def test_expand_tags_deduplicates_rpcs_and_handles_none_tag(self) -> None:
        msg = MessageRecord(
            id="m1",
            chat_id="c1",
            ordinal=0,
            role="assistant",
            text="done",
            artifacts=(ArtifactRecord(id="art_hash_1", kind="code", name="a.py", size_bytes=42),),
            sources=(SourceRecord(id="s1", url="https://example.com", title="Ex"),),
        )
        get_all = AsyncMock(return_value=(msg,))
        get_tag = AsyncMock(return_value=None)
        backend = SimpleNamespace(
            chats=SimpleNamespace(get_all_messages=get_all),
            tags=SimpleNamespace(get=get_tag),
        )
        text = "Check @artifact:`a.py`@size and @artifact:`a.py`@hash and @sources and @unknown_tag"
        accepted = {
            "@artifact:`a.py`@size",
            "@artifact:`a.py`@hash",
            "@sources",
            "@unknown_tag",
        }
        atoms = revalidate_atoms(text, accepted)
        expanded = await expand_tags_for_send(
            text, atoms, backend=backend, account_key="chatgpt:main", active_chat_id="c1"
        )
        self.assertIn("42 bytes", expanded)
        self.assertIn("art_hash_1", expanded)
        self.assertIn("https://example.com", expanded)
        self.assertIn("@unknown_tag", expanded)
        # Single RPC fetch for active_chat_id despite 3 atoms referencing it
        get_all.assert_awaited_once_with("c1")


class Locale24HygieneAuditTests(unittest.TestCase):
    def test_all_24_locales_strict_structure_parity_placeholders_and_translations(self) -> None:
        lang_dir = Path(__file__).resolve().parents[1] / "src" / "tui" / "lang"
        locale_files = sorted(lang_dir.glob("*.json"))
        self.assertEqual(len(locale_files), 24)
        self.assertEqual(len(available_locales()), 24)

        en_raw = json.loads((lang_dir / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(set(en_raw.keys()), {"ui", "commands"})
        en_ui: dict[str, str] = en_raw["ui"]
        en_cmds: dict[str, dict[str, object]] = en_raw["commands"]

        # Critical runtime keys must live inside "ui", never top-level
        self.assertIn("model_switched_temporary", en_ui)
        self.assertIn("model_switched_project_only", en_ui)
        self.assertNotIn("toast_schedule_created", en_ui)
        self.assertEqual(set(en_cmds.keys()), {c.name for c in COMMANDS})

        formatter = string.Formatter()

        def _placeholders(template: str) -> set[str]:
            return {fname for _, fname, _, _ in formatter.parse(template) if fname is not None}

        en_placeholders = {k: _placeholders(v) for k, v in en_ui.items()}

        for path in locale_files:
            code = path.stem
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(
                set(raw.keys()),
                {"ui", "commands"},
                msg=f"{code}.json has stray top-level keys: {set(raw.keys()) - {'ui', 'commands'}}",
            )
            self.assertEqual(set(raw["ui"].keys()), set(en_ui.keys()), msg=f"{code} ui key drift")
            self.assertEqual(
                set(raw["commands"].keys()),
                set(en_cmds.keys()),
                msg=f"{code} command key drift",
            )
            bundle, err = load_language_checked(code)
            self.assertIsNone(err, msg=f"{code} load error: {err}")
            # Verify model_switched_* actually resolves via bundle.t() and formats {model}
            msg_temp = bundle.t("model_switched_temporary", model="GPT-5")
            msg_proj = bundle.t("model_switched_project_only", model="GPT-5")
            self.assertIn("GPT-5", msg_temp)
            self.assertIn("GPT-5", msg_proj)
            self.assertNotEqual(msg_temp, "model_switched_temporary")
            self.assertNotEqual(msg_proj, "model_switched_project_only")

            for key, en_ph in en_placeholders.items():
                val = raw["ui"][key]
                self.assertIsInstance(val, str)
                self.assertTrue(val.strip(), msg=f"{code}.ui.{key} is empty")
                self.assertEqual(
                    _placeholders(val),
                    en_ph,
                    msg=f"{code}.ui.{key} placeholder mismatch",
                )

            for cname, en_doc in en_cmds.items():
                cdoc = raw["commands"][cname]
                self.assertEqual(
                    set(cdoc.keys()),
                    set(en_doc.keys()),
                    msg=f"{code}.commands.{cname} subfield drift",
                )
                self.assertTrue(str(cdoc.get("desc", "")).strip())
                if code != "en":
                    self.assertNotEqual(
                        cdoc["desc"],
                        en_doc["desc"],
                        msg=f"{code}.commands.{cname}.desc left untranslated in English",
                    )

        # Windows locale detection covers az and tk too
        for win_name, expected in (
            ("Azerbaijani_Azerbaijan", "az"),
            ("Turkmen_Turkmenistan", "tk"),
        ):
            with (
                patch.dict("os.environ", {}, clear=True),
                patch("locale.getlocale", return_value=(win_name, "1254")),
            ):
                self.assertEqual(
                    detect_system_locale(available=available_locales(), platform="linux"),
                    expected,
                )


class CompleterPerformanceBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_dataset_completer_and_model_ranking_perf_budgets(self) -> None:
        accounts = tuple(
            AccountInfo(
                key=f"{prov}:acc{i}",
                provider=prov,
                label=f"Account {prov} {i}",
                enabled=True,
                authenticated=True,
                capabilities=_V2_CAPS_BY_PROVIDER[prov],
            )
            for i, prov in enumerate(("chatgpt", "gemini", "claude", "grok"))
        )
        projects_by_acc = {
            acc.key: tuple(
                ProjectRecord(
                    id=f"p_{acc.provider}_{j}",
                    account_key=acc.key,
                    remote_id=None,
                    name=f"Project {acc.provider.title()} {j:02d}",
                )
                for j in range(13 if i < 2 else 12)
            )
            for i, acc in enumerate(accounts)
        }
        chats_by_acc: dict[str, tuple[ChatSummary, ...]] = {}
        for i, acc in enumerate(accounts):
            projs = projects_by_acc[acc.key]
            chats_by_acc[acc.key] = tuple(
                ChatSummary(
                    id=f"c_{acc.provider}_{j:03d}",
                    account_key=acc.key,
                    remote_id=None,
                    title=f"Discussion about Topic {j:03d} ({acc.provider})",
                    project_id=projs[j % len(projs)].id if j % 2 == 0 else None,
                    updated_at=float(1_700_000_000 + j * 10 + i),
                )
                for j in range(125)
            )
        models_30 = tuple(
            [
                ModelInfo(id="gpt-5-2", title="GPT-5.2", provider="chatgpt", rank=1),
                ModelInfo(
                    id="gpt-5-2-instant", title="GPT-5.2 Instant", provider="chatgpt", rank=2
                ),
                ModelInfo(
                    id="gpt-5-2-thinking",
                    title="GPT-5.2 Thinking",
                    provider="chatgpt",
                    efforts=(EffortOption("low", "Low", 0), EffortOption("high", "High", 1)),
                    default_effort="high",
                    rank=3,
                ),
                ModelInfo(id="gpt-5-2-mini", title="GPT-5.2 Mini", provider="chatgpt", rank=4),
                ModelInfo(
                    id="gpt-5-2-t-mini", title="GPT-5.2 Thinking Mini", provider="chatgpt", rank=5
                ),
                ModelInfo(
                    id="gpt-5-2-wm",
                    title="GPT-5.2 Work",
                    provider="chatgpt",
                    work_mode=True,
                    supports_temporary=False,
                    supports_project_only=False,
                    rank=6,
                ),
            ]
            + [
                ModelInfo(
                    id=f"gpt-4-{k}-instant",
                    title=f"GPT-4.{k} Instant",
                    provider="chatgpt",
                    rank=10 + k,
                )
                for k in range(1, 15)
            ]
            + [
                ModelInfo(
                    id=f"claude-sonnet-4-{k}",
                    title=f"Claude Sonnet 4.{k}",
                    provider="claude",
                    efforts=(EffortOption("standard", "Standard", 0),),
                    rank=30 + k,
                )
                for k in range(1, 11)
            ]
        )
        tags = tuple(TagRecord(name=f"tag_{i:03d}", value=f"Macro {i}") for i in range(100))

        app, _ = _make_stub_app(
            accounts=accounts,
            models_by_acc={acc.key: models_30 for acc in accounts},
            projects_by_acc=projects_by_acc,
            chats_by_acc=chats_by_acc,
        )
        app.completion_cache._tags = (time.monotonic(), tags)

        # Derived cache reuse and invalidation correctness
        all_chats_1 = await app.completion_cache.get_all_chats(
            app.backend, prefer_account=accounts[0].key
        )
        all_chats_2 = await app.completion_cache.get_all_chats(
            app.backend, prefer_account=accounts[0].key
        )
        self.assertIs(all_chats_1, all_chats_2)
        self.assertEqual(len(all_chats_1), 500)
        app.completion_cache.set_chats(accounts[0].key, chats_by_acc[accounts[0].key][:10])
        all_chats_3 = await app.completion_cache.get_all_chats(
            app.backend, prefer_account=accounts[0].key
        )
        self.assertEqual(len(all_chats_3), 385)
        app.completion_cache.set_chats(accounts[0].key, chats_by_acc[accounts[0].key])

        # Warm caches, then measure averages over 50 iterations
        await build_slash_picker(app, "/chat-open ", 11)
        await build_slash_picker(app, "/model ", 7)
        await build_at_picker(app, "@chat:Topic", 11)
        await eligible_models_for_pane(app, app.workspace.focused, prefer_cache=True)

        iters = 50
        t0 = time.perf_counter()
        for _ in range(iters):
            res = await build_slash_picker(app, "/chat-open ", 11)
            self.assertIsNotNone(res)
        chat_open_ms = (time.perf_counter() - t0) * 1000 / iters

        t0 = time.perf_counter()
        for _ in range(iters):
            res = await build_slash_picker(app, "/model ", 7)
            self.assertIsNotNone(res)
        model_ms = (time.perf_counter() - t0) * 1000 / iters

        t0 = time.perf_counter()
        for _ in range(iters):
            res = await build_at_picker(app, "@chat:Topic", 11)
            self.assertIsNotNone(res)
        at_chat_ms = (time.perf_counter() - t0) * 1000 / iters

        t0 = time.perf_counter()
        for _ in range(iters):
            pairs = await eligible_models_for_pane(app, app.workspace.focused, prefer_cache=True)
            self.assertGreater(len(pairs), 0)
        eligible_ms = (time.perf_counter() - t0) * 1000 / iters

        t0 = time.perf_counter()
        for _ in range(iters):
            sorted_m = sort_models_latest_first(models_30)
            self.assertGreater(len(sorted_m), 0)
        sort_ms = (time.perf_counter() - t0) * 1000 / iters

        # Generous budgets well above optimized latency (~0.01-0.7ms) so CI never flakes
        self.assertLess(chat_open_ms, 15.0, f"/chat-open 500 chats too slow: {chat_open_ms:.2f}ms")
        self.assertLess(model_ms, 5.0, f"/model 4x30 too slow: {model_ms:.2f}ms")
        self.assertLess(at_chat_ms, 2.0, f"@chat: completion too slow: {at_chat_ms:.2f}ms")
        self.assertLess(eligible_ms, 2.0, f"eligible_models_for_pane too slow: {eligible_ms:.2f}ms")
        self.assertLess(sort_ms, 5.0, f"sort_models_latest_first too slow: {sort_ms:.2f}ms")


class UxPolishFeaturesTests(unittest.IsolatedAsyncioTestCase):
    def _attach_confirm_spy(self, app: SimpleNamespace) -> list[dict[str, object]]:
        confirms: list[dict[str, object]] = []

        def _open_confirm(
            *,
            question: str,
            yes_label: str,
            no_label: str,
            on_yes: object,
            on_no: object = None,
        ) -> None:
            confirms.append(
                {
                    "question": question,
                    "yes_label": yes_label,
                    "no_label": no_label,
                    "on_yes": on_yes,
                    "on_no": on_no,
                }
            )

        app.pickers = SimpleNamespace(open_confirm_picker=_open_confirm)
        app.picker = SimpleNamespace(model=None, show_model=Mock())
        return confirms

    async def test_multi_delete_strict_quoting_and_confirm_rules(self) -> None:
        acc = AccountInfo(
            key="chatgpt:a1",
            provider="chatgpt",
            label="Work",
            enabled=True,
            capabilities=_V2_CAPS_BY_PROVIDER["chatgpt"],
        )
        chats = (
            ChatSummary(id="c1", account_key=acc.key, remote_id="r1", title="Alpha"),
            ChatSummary(id="c2", account_key=acc.key, remote_id="r2", title="Beta"),
            ChatSummary(id="c3", account_key=acc.key, remote_id="r3", title="Dup"),
            ChatSummary(id="c4", account_key=acc.key, remote_id="r4", title="Dup"),
        )
        deleted_chats: list[str] = []
        deleted_projects: list[str] = []
        deleted_accounts: list[str] = []

        async def _del_chat(cid: str) -> None:
            deleted_chats.append(cid)

        async def _del_proj(pid: str) -> None:
            deleted_projects.append(pid)

        async def _del_acc(ak: str) -> None:
            deleted_accounts.append(ak)

        backend = SimpleNamespace(
            chats=SimpleNamespace(
                delete=AsyncMock(side_effect=_del_chat),
                list=AsyncMock(
                    return_value=ChatPage(items=chats, offset=0, limit=5000, has_more=False)
                ),
            ),
            projects=SimpleNamespace(
                delete=AsyncMock(side_effect=_del_proj),
                list=AsyncMock(return_value=()),
            ),
            accounts=SimpleNamespace(
                remove=AsyncMock(side_effect=_del_acc),
                list=AsyncMock(return_value=(acc,)),
            ),
        )
        proj = ProjectRecord(id="p1", account_key=acc.key, remote_id="rp1", name="Roadmap")
        app, toasts = _make_stub_app(
            accounts=(acc,),
            chats_by_acc={acc.key: chats},
            projects_by_acc={acc.key: (proj,)},
            backend=backend,
        )
        app.pickers = SimpleNamespace()
        confirms = self._attach_confirm_spy(app)

        # Single unquoted allowed; multiple unquoted rejected via execute_command
        await execute_command(app, "/chat-delete Alpha Beta")
        self.assertEqual(deleted_chats, [])
        self.assertEqual(toasts[-1], app.lang.t("toast_delete_requires_quotes", cmd="chat-delete"))
        toasts.clear()

        # Single unique chat delete executes immediately without confirm
        await execute_command(app, "/chat-delete Alpha")
        self.assertEqual(deleted_chats, ["c1"])
        self.assertEqual(confirms, [])
        self.assertIn("1", toasts[-1])

        # Multiple quoted chat delete requires confirm and executes all on Yes
        deleted_chats.clear()
        toasts.clear()
        await execute_command(app, '/chat-delete "Alpha" "Beta"')
        self.assertEqual(len(confirms), 1)
        self.assertEqual(confirms[0]["yes_label"], app.lang.t("yes"))
        self.assertEqual(confirms[0]["no_label"], app.lang.t("no"))
        self.assertNotIn("url", str(confirms[0]["yes_label"]).lower())
        self.assertIn("2", str(confirms[0]["question"]))
        await confirms.pop()["on_yes"]()  # type: ignore[misc]
        self.assertEqual(deleted_chats, ["c1", "c2"])

        # Ambiguous duplicate name explicitly typed triggers confirm with count
        deleted_chats.clear()
        toasts.clear()
        await execute_command(app, '/chat-delete "Dup"')
        self.assertEqual(len(confirms), 1)
        self.assertIn("2", str(confirms[0]["question"]))
        await confirms.pop()["on_yes"]()  # type: ignore[misc]
        self.assertEqual(deleted_chats, ["c3", "c4"])

        # Partial not-found reports partial summary toast
        deleted_chats.clear()
        toasts.clear()
        await execute_command(app, '/chat-delete "Alpha" "Missing"')
        self.assertEqual(deleted_chats, ["c1"])
        self.assertIn("1", toasts[-1])

        # /project-delete always confirms even for 1 item
        await execute_command(app, '/project-delete "Roadmap"')
        self.assertEqual(len(confirms), 1)
        self.assertEqual(deleted_projects, [])
        await confirms.pop()["on_yes"]()  # type: ignore[misc]
        self.assertEqual(deleted_projects, ["p1"])

        # /account-delete always confirms even for 1 item
        await execute_command(app, '/account-delete "Work"')
        self.assertEqual(len(confirms), 1)
        self.assertEqual(deleted_accounts, [])
        await confirms.pop()["on_yes"]()  # type: ignore[misc]
        self.assertEqual(deleted_accounts, [acc.key])

    async def test_multi_delete_completer_quotes_duplicates_and_excludes_selected(self) -> None:
        from tui.commands.completer.core import should_auto_execute_arg_payload

        acc = AccountInfo(
            key="chatgpt:a1",
            provider="chatgpt",
            label="Work",
            enabled=True,
            capabilities=_V2_CAPS_BY_PROVIDER["chatgpt"],
        )
        chats = (
            ChatSummary(id="c1", account_key=acc.key, remote_id="r1", title="Unique"),
            ChatSummary(id="c2", account_key=acc.key, remote_id="r2", title="Dup"),
            ChatSummary(id="c3", account_key=acc.key, remote_id="r3", title="Dup"),
        )
        app, _ = _make_stub_app(accounts=(acc,), chats_by_acc={acc.key: chats})

        self.assertFalse(should_auto_execute_arg_payload('/chat-delete "Unique"'))
        self.assertFalse(should_auto_execute_arg_payload('/project-delete "Proj"'))
        self.assertFalse(should_auto_execute_arg_payload('/account-delete "Work"'))

        res1 = await build_slash_picker(app, "/chat-delete ", len("/chat-delete "))
        self.assertIsNotNone(res1)
        assert res1 is not None
        self.assertTrue(res1.no_trailing_space)
        payloads = {opt.payload for opt in res1.items}
        self.assertIn('/chat-delete "Unique"', payloads)
        self.assertIn('/chat-delete "c2"', payloads)
        self.assertIn('/chat-delete "c3"', payloads)
        self.assertNotIn('/chat-delete "Dup"', payloads)

        # Already-added argument must be excluded on subsequent Space
        res2 = await build_slash_picker(
            app, '/chat-delete "Unique" ', len('/chat-delete "Unique" ')
        )
        self.assertIsNotNone(res2)
        assert res2 is not None
        payloads2 = {opt.payload for opt in res2.items}
        self.assertNotIn('/chat-delete "Unique" "Unique"', payloads2)
        self.assertIn('/chat-delete "Unique" "c2"', payloads2)
        self.assertIn('/chat-delete "Unique" "c3"', payloads2)

    async def test_project_details_active_project_picker_and_all_chats(self) -> None:
        acc = AccountInfo(
            key="chatgpt:a1",
            provider="chatgpt",
            label="Work",
            enabled=True,
            capabilities=_V2_CAPS_BY_PROVIDER["chatgpt"],
        )
        proj = ProjectRecord(
            id="p1",
            account_key=acc.key,
            remote_id="rp1",
            name="Core",
            instructions="Always be concise.",
        )
        proj_chats = tuple(
            ChatSummary(
                id=f"c{i}",
                account_key=acc.key,
                remote_id=f"r{i}",
                title=f"Chat {i}",
                project_id="p1",
            )
            for i in range(15)
        )
        backend = SimpleNamespace(
            projects=SimpleNamespace(
                get=AsyncMock(return_value=proj),
                list_attachments=AsyncMock(return_value=()),
            ),
        )
        app, _ = _make_stub_app(
            accounts=(acc,),
            projects_by_acc={acc.key: (proj,)},
            chats_by_acc={acc.key: proj_chats},
            backend=backend,
        )
        self._attach_confirm_spy(app)

        # No arg + no active project -> opens picker
        await execute_command(app, "/project-details")
        app.picker.show_model.assert_called_once()
        model = app.picker.show_model.call_args.args[0]
        self.assertEqual(model.mode, "project_select")

        # No arg + active pane project -> renders card with ALL 15 chats & instructions
        app.workspace.focused.project_id = "p1"
        await execute_command(app, "/project-details")
        card = app.workspace.focused.ephemeral_card
        self.assertIsNotNone(card)
        assert card is not None
        self.assertEqual(card.kind, "help")
        self.assertIn("Always be concise.", card.body)
        for i in range(15):
            self.assertIn(f"Chat {i}", card.body)

    async def test_panel_swap_mode_navigation_confirm_and_escape(self) -> None:
        from tui.controllers.actions import ActionsController

        p0 = PaneState(pane_id="p0", created_seq=1)
        p1 = PaneState(pane_id="p1", created_seq=2)
        p2 = PaneState(pane_id="p2", created_seq=3)
        panes = {"p0": p0, "p1": p1, "p2": p2}
        app, _ = _make_stub_app(pane=p0)
        app.workspace.panes = panes
        app.workspace.pane_ids = lambda: list(panes.keys())
        app.workspace.pane_id_in_direction = lambda *_a, **_kw: None
        app._swap_source_pane_id = None
        app._swap_target_pane_id = None
        app._leader_active = False
        app._workspace_dimensions = lambda: (120, 40)
        app.picker = SimpleNamespace(model=None)
        app.pickers = SimpleNamespace(handle_shortcut_capture_key=lambda _k: False)
        app.complete_pane_swap = AsyncMock()
        app.composer = SimpleNamespace(accepted_tag_raws=set())
        app._chord_active = False
        app._chord_prefix = None

        ctrl = ActionsController(app)
        ctrl.dispatch_bound_action("pane_swap")
        self.assertEqual(app._swap_source_pane_id, "p0")
        self.assertEqual(app._swap_target_pane_id, "p1")

        # Arrow right / Tab cycles target skipping source p0
        ev = SimpleNamespace(key="right", character=None, prevent_default=Mock(), stop=Mock())
        await ctrl.handle_key(ev)
        self.assertEqual(app._swap_target_pane_id, "p2")
        ev_wrap = SimpleNamespace(key="tab", character=None, prevent_default=Mock(), stop=Mock())
        await ctrl.handle_key(ev_wrap)
        self.assertEqual(app._swap_target_pane_id, "p1")

        # Enter confirms swap with currently highlighted target
        ev_enter = SimpleNamespace(key="enter", character=None, prevent_default=Mock(), stop=Mock())
        await ctrl.handle_key(ev_enter)
        app.complete_pane_swap.assert_awaited_once_with("p1")

        # Pressing Escape clears both source and target
        app._swap_source_pane_id = "p0"
        app._swap_target_pane_id = "p2"
        app.voice = SimpleNamespace(is_active=False)
        app.grid = SimpleNamespace(pane_views={})
        ctrl.handle_escape_stack()
        self.assertIsNone(app._swap_source_pane_id)
        self.assertIsNone(app._swap_target_pane_id)

    async def test_chat_sync_uses_localized_toasts_and_sidebar_desc_clean(self) -> None:
        app, toasts = _make_stub_app()
        app.run_chat_sync_now = Mock()

        await execute_command(app, "/chat-sync")
        self.assertEqual(toasts[-1], app.lang.t("toast_chat_sync_no_chat"))
        app.run_chat_sync_now.assert_not_called()

        app.workspace.focused.chat_id = "tmp1"
        app.workspace.focused.temporary = True
        await execute_command(app, "/chat-sync")
        self.assertEqual(toasts[-1], app.lang.t("toast_chat_sync_temp"))
        app.run_chat_sync_now.assert_not_called()

        app.workspace.focused.temporary = False
        app.workspace.focused.chat_id = "c1"
        await execute_command(app, "/chat-sync")
        app.run_chat_sync_now.assert_called_once_with("c1", notify=True)
        self.assertEqual(toasts[-1], app.lang.t("toast_chat_sync_started"))

        for loc in available_locales():
            lang, _ = load_language_checked(loc)
            desc = lang.cmd("sidebar").desc.lower()
            self.assertNotIn("animated", desc, f"{loc}: sidebar desc still mentions animated")
            self.assertNotIn("animasyonlu", desc, f"{loc}: sidebar desc still mentions animasyonlu")

    async def test_confirm_picker_closes_on_enter_and_model_picker_uses_cache_first(self) -> None:
        from tui.controllers.picker import PickerController

        acc = AccountInfo(
            key="chatgpt:a1",
            provider="chatgpt",
            label="Work",
            enabled=True,
            capabilities=_V2_CAPS_BY_PROVIDER["chatgpt"],
        )
        m1 = ModelInfo(
            id="gpt-6-2-instant",
            title="GPT-6.2 Instant",
            provider="chatgpt",
            default_effort="instant",
            efforts=(EffortOption("instant", "Instant", 0),),
            rank=1,
        )
        app, _ = _make_stub_app(accounts=(acc,), models_by_acc={acc.key: (m1,)})
        shown: list[object] = []

        def _show_model(model: object) -> None:
            app.picker.model = model
            shown.append(model)

        app.picker = SimpleNamespace(model=None, show_model=_show_model)
        ctrl = PickerController(app)

        called: list[str] = []
        ctrl.open_confirm_picker(
            question="Delete 2 items?",
            yes_label=app.lang.t("yes"),
            no_label=app.lang.t("no"),
            on_yes=lambda: called.append("yes"),
            on_no=lambda: called.append("no"),
        )
        self.assertIsNotNone(app.picker.model)
        confirm_model = app.picker.model
        assert confirm_model is not None
        self.assertEqual(confirm_model.items[0].kind, "yes")
        self.assertEqual(confirm_model.items[1].kind, "no")
        confirm_model.on_accept(confirm_model.items[0])
        self.assertIsNone(app.picker.model)
        self.assertEqual(called, ["yes"])

        prefer_flags: list[bool] = []

        async def _fake_eligible(_app: object, _pane: object, *, prefer_cache: bool = True):
            prefer_flags.append(prefer_cache)
            return [(acc, m1)]

        bg_coros: list[object] = []
        app._spawn_bg = lambda c: bg_coros.append(c)
        with patch("tui.controllers.picker.eligible_models_for_pane", _fake_eligible):
            await ctrl.open_model_picker()
        self.assertEqual(prefer_flags, [True])
        self.assertIsNotNone(app.picker.model)
        for c in bg_coros:
            if hasattr(c, "close"):
                c.close()


if __name__ == "__main__":
    unittest.main()
