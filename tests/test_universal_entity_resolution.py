"""Unit and regression tests for universal entity disambiguation and scoped flags."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from tui.commands.completer.core import split_arg_tail
from tui.commands.completer.tags import build_slash_picker
from tui.commands.entities import (
    disambiguate_entities,
    entity_id_tail,
    entity_matches_query,
    format_ambiguous_message,
    format_entity_detail,
    format_entity_token,
    resolve_single_entity,
)
from tui.commands.flags import (
    COMMAND_FLAGS,
    format_flag_value,
    parse_command_flags,
    parse_flags_for_command,
)
from tui.commands.handlers._shared import parse_multi_delete_queries, resolve_account_key
from tui.commands.handlers.project import _h_project_rename
from tui.commands.handlers.system import _h_sync


def _make_stub_app(accounts, projects, *, active_account: str, backend=None):
    toasts: list[str] = []
    synced: list[str | None] = []

    class _Cache:
        async def get_accounts(self, _b: object, **_kw: object):
            return accounts

        async def get_all_projects(self, _b: object, **_kw: object):
            return projects

        async def get_projects(self, _b: object, ak: str, **_kw: object):
            return [p for p in projects if p.account_key == ak]

        def set_projects(self, _ak: str, _items: object) -> None:
            pass

    pane = SimpleNamespace(account_key=active_account, chat_id=None, project_id=None)
    app = SimpleNamespace(
        backend=backend or object(),
        completion_cache=_Cache(),
        lang=SimpleNamespace(t=lambda key, **kw: f"{key}:{kw.get('account', '')}"),
        workspace=SimpleNamespace(focused=pane, panes={"p1": pane}),
        capabilities_for=lambda _ak: None,
        shortcuts=SimpleNamespace(key_for=lambda _name: ""),
        notify_toast=toasts.append,
        run_background_sync_now=lambda account_key=None, **_kw: synced.append(account_key),
        sync_ui=lambda: None,
    )
    return app, pane, toasts, synced


class UniversalEntityResolutionTests(unittest.TestCase):
    def test_entity_id_tail_and_identical_leaf_fallback(self) -> None:
        self.assertEqual(
            entity_id_tail("gemini:gemini::proj::notebooks/5f507e91-5791-4811-80ee-716232b35ff3"),
            "5f507e91-5791-4811-80ee-716232b35ff3",
        )
        self.assertEqual(entity_id_tail("chatgpt:main"), "chatgpt:main")

        items = [
            SimpleNamespace(id="g:1::proj::notebooks/123456", name="Dup", account_key="g:1"),
            SimpleNamespace(id="g:1::proj::projects/123456", name="Dup", account_key="g:1"),
        ]
        meta = disambiguate_entities(
            items,
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertEqual(meta[items[0].id].short_suffix, items[0].id)
        self.assertEqual(meta[items[1].id].short_suffix, items[1].id)

    def test_disambiguation_rules_unique_cross_account_and_same_account(self) -> None:
        items = [
            SimpleNamespace(id="a::proj::111111aaaaaa", name="Unique", account_key="a:main"),
            SimpleNamespace(
                id="gemini:g::proj::notebooks/5f50-716232b35ff3",
                name="Bilgisayar Bilimleri",
                account_key="gemini:g",
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-6a0653-eab3ad6",
                name="Bilgisayar Bilimleri",
                account_key="chatgpt:c",
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-aaaa11223344", name="Dup", account_key="chatgpt:c"
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-bbbb11223344", name="Dup", account_key="chatgpt:c"
            ),
        ]
        meta = disambiguate_entities(
            items,
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )

        u = meta[items[0].id]
        self.assertEqual(format_entity_token("Unique", "a:main", u), "`Unique`")
        self.assertEqual(format_entity_detail("a:main", "main", u, multi_acc=False), "")
        self.assertEqual(format_entity_detail("a:main", "main", u, multi_acc=True), "main")

        g = meta[items[1].id]
        self.assertEqual(
            format_entity_token("Bilgisayar Bilimleri", "gemini:g", g),
            "`Bilgisayar Bilimleri` -a:gemini:g",
        )
        self.assertEqual(
            format_entity_detail("gemini:g", "gemini:g", g, multi_acc=True), "gemini:g"
        )

        d1, d2 = meta[items[3].id], meta[items[4].id]
        self.assertNotEqual(d1.short_suffix, d2.short_suffix)
        self.assertGreater(len(d1.short_suffix), 6)
        self.assertIn("…", format_entity_detail("chatgpt:c", "c", d1, multi_acc=False))
        self.assertEqual(format_entity_token("Dup", "chatgpt:c", d1), f"`{d1.short_suffix}`")

    def test_resolve_and_ambiguity_messages(self) -> None:
        items = [
            SimpleNamespace(
                id="gemini:g::proj::notebooks/abc-11112222", name="BB", account_key="gemini:g"
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-xyz-99998888", name="BB", account_key="chatgpt:c"
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-aaa-12345678", name="Work", account_key="chatgpt:c"
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-bbb-87654321", name="Work", account_key="chatgpt:c"
            ),
        ]
        m, amb = resolve_single_entity(
            items,
            "BB",
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertIsNone(m)
        err = format_ambiguous_message(
            "BB", amb, id_fn=lambda p: p.id, account_fn=lambda p: p.account_key
        )
        self.assertIn("-a:gemini:g", err)
        self.assertIn("-a:chatgpt:c", err)

        m, amb = resolve_single_entity(
            items,
            "BB",
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
            account_q="gemini:g",
        )
        self.assertIs(m, items[0])
        self.assertEqual(amb, [])

        m, amb = resolve_single_entity(
            items,
            "…654321",
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertIs(m, items[3])
        self.assertEqual(amb, [])

        diff_name_same_acc = [
            SimpleNamespace(
                id="chatgpt:c::chat::aaa-111222", title="Alpha", account_key="chatgpt:c"
            ),
            SimpleNamespace(
                id="chatgpt:c::chat::bbb-111222", title="Beta", account_key="chatgpt:c"
            ),
        ]
        msg = format_ambiguous_message(
            "111222", diff_name_same_acc, id_fn=lambda c: c.id, account_fn=lambda c: c.account_key
        )
        self.assertNotIn("-a:chatgpt:c", msg)
        self.assertIn("a-111222", msg)
        self.assertIn("b-111222", msg)

        accs = [
            SimpleNamespace(key="chatgpt:work1", label="Work", provider="chatgpt"),
            SimpleNamespace(key="chatgpt:work2", label="Work", provider="chatgpt"),
        ]
        acc_msg = format_ambiguous_message(
            "Work",
            accs,
            id_fn=lambda a: a.key,
            account_fn=lambda a: a.key,
            allow_account_flag=False,
        )
        self.assertNotIn("-a:", acc_msg)
        self.assertIn('"chatgpt:work1"', acc_msg)
        self.assertIn('"chatgpt:work2"', acc_msg)

    def test_flags_quoting_tail_search_and_multi_delete_parsing(self) -> None:
        self.assertEqual(format_flag_value("gemini:gemini"), "gemini:gemini")
        self.assertEqual(format_flag_value("my work"), '"my work"')
        self.assertEqual({s.name for s in COMMAND_FLAGS["project-details"]}, {"wp", "a"})
        self.assertEqual({s.name for s in COMMAND_FLAGS["chat-open"]}, {"np", "p", "wp", "a"})
        self.assertEqual({s.name for s in COMMAND_FLAGS["account-verify"]}, {"wp"})

        p_mid = parse_flags_for_command("project-chat-open", ["Work", "-a:my work", "Chat One"])
        p_end = parse_command_flags(
            ["Work", "Chat One", "-a:my work"], COMMAND_FLAGS["project-chat-open"]
        )
        self.assertEqual(p_mid.positional, ["Work", "Chat One"])
        self.assertEqual(p_end.positional, ["Work", "Chat One"])
        self.assertEqual(p_mid.format_prefix(COMMAND_FLAGS["project-chat-open"]), '-a:"my work" ')

        self.assertEqual(split_arg_tail('-a:"my work'), (["-a:my work"], False))
        self.assertTrue(
            entity_matches_query("b35ff3", entity_id="g::proj::notebooks/5f50-b35ff3", name="BB")
        )

        toasts: list[str] = []
        app = SimpleNamespace(
            _current_cmd_tokens_quoted=[("-weird", True), ("-a:chatgpt:c", False)],
            notify_toast=toasts.append,
            lang=SimpleNamespace(t=lambda key, **_kw: key),
        )
        self.assertEqual(
            parse_multi_delete_queries(app, "project-delete", ["-weird", "-a:chatgpt:c"]),
            ["-weird"],
        )  # type: ignore[arg-type]
        self.assertEqual(toasts, [])
        app._current_cmd_tokens_quoted = [("-p:foo", True)]
        self.assertEqual(parse_multi_delete_queries(app, "project-delete", ["-p:foo"]), ["-p:foo"])  # type: ignore[arg-type]


class UniversalSlashPickerTests(unittest.IsolatedAsyncioTestCase):
    async def test_picker_flags_quoting_and_disambiguation(self) -> None:
        accounts = [
            SimpleNamespace(key="gemini:gemini", provider="gemini", label="Gemini", enabled=True),
            SimpleNamespace(key="chatgpt:my work", provider="chatgpt", label="Work", enabled=True),
        ]
        projects = [
            SimpleNamespace(
                id="gemini:gemini::proj::notebooks/5f50-b35ff3",
                name="BB",
                account_key="gemini:gemini",
            ),
            SimpleNamespace(
                id="chatgpt:my work::proj::g-p-6a0653-eab3ad6",
                name="BB",
                account_key="chatgpt:my work",
            ),
            SimpleNamespace(
                id="chatgpt:my work::proj::g-p-aaa-11112222",
                name="Work",
                account_key="chatgpt:my work",
            ),
            SimpleNamespace(
                id="chatgpt:my work::proj::g-p-bbb-33334444",
                name="Work",
                account_key="chatgpt:my work",
            ),
        ]
        app, _, _, _ = _make_stub_app(accounts, projects, active_account="chatgpt:my work")

        flag_menu = await build_slash_picker(app, "/project-details -", len("/project-details -"))  # type: ignore[arg-type]
        assert flag_menu is not None
        self.assertEqual([o.label for o in flag_menu.items], ["-wp:", "-a:"])

        acc_menu = await build_slash_picker(
            app, "/project-details -a:", len("/project-details -a:")
        )  # type: ignore[arg-type]
        assert acc_menu is not None
        self.assertEqual(
            [o.label for o in acc_menu.items], ["-a:gemini:gemini", '-a:"chatgpt:my work"']
        )

        p_menu = await build_slash_picker(app, "/chat-open -p:", len("/chat-open -p:"))  # type: ignore[arg-type]
        assert p_menu is not None
        payloads = [o.payload for o in p_menu.items]
        self.assertTrue(any("-p:BB" in pl for pl in payloads))
        self.assertTrue(any("-p:112222" in pl for pl in payloads))
        self.assertTrue(any("-p:334444" in pl for pl in payloads))
        self.assertTrue(all("::proj::" not in o.detail for o in p_menu.items))

        proj_picker = await build_slash_picker(app, "/project-details ", len("/project-details "))  # type: ignore[arg-type]
        assert proj_picker is not None
        by_id = {o.id: o for o in proj_picker.items}
        self.assertEqual(by_id[projects[0].id].payload, "/project-details `BB` -a:gemini:gemini")
        self.assertEqual(
            by_id[projects[1].id].payload, '/project-details `BB` -a:"chatgpt:my work"'
        )
        self.assertEqual(by_id[projects[2].id].payload, "/project-details `112222`")
        self.assertIn("…112222", by_id[projects[2].id].detail)
        self.assertTrue(all("::proj::" not in o.detail for o in proj_picker.items))

    async def test_handler_sync_account_ambiguity_and_cross_account_rename(self) -> None:
        accounts = [
            SimpleNamespace(key="chatgpt:work1", provider="chatgpt", label="Work", enabled=True),
            SimpleNamespace(key="chatgpt:work2", provider="chatgpt", label="Work", enabled=True),
            SimpleNamespace(key="gemini:gem", provider="gemini", label="Gem", enabled=True),
        ]
        projects = [
            SimpleNamespace(id="gemini:gem::proj::abc123", name="Other", account_key="gemini:gem")
        ]
        renamed: list[tuple[str, str]] = []

        class _ProjectsApi:
            async def rename(self, pid: str, name: str) -> SimpleNamespace:
                renamed.append((pid, name))
                return SimpleNamespace(id=pid, name=name)

            async def list(self, _ak: str, sync: bool = False):
                del sync
                return projects

        app, pane, toasts, synced = _make_stub_app(
            accounts,
            projects,
            active_account="chatgpt:work1",
            backend=SimpleNamespace(projects=_ProjectsApi()),
        )
        await resolve_account_key(app, "Work")  # type: ignore[arg-type]
        self.assertTrue(app._last_resolve_ambiguous)
        self.assertIn('"chatgpt:work1"', toasts[-1])
        self.assertNotIn("-a:", toasts[-1])

        await _h_sync(app, pane, "sync", ["-wp:gemini"])  # type: ignore[arg-type]
        self.assertEqual(synced, ["gemini:gem"])
        await _h_sync(app, pane, "sync", ["-wp:chatgpt", "Work"])  # type: ignore[arg-type]
        self.assertEqual(synced, ["gemini:gem"])

        await _h_project_rename(app, pane, "project-rename", ["Other", "Renamed"])  # type: ignore[arg-type]
        self.assertEqual(renamed, [("gemini:gem::proj::abc123", "Renamed")])


if __name__ == "__main__":
    unittest.main()
