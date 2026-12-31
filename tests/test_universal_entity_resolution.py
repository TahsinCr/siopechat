"""Unit tests for universal entity disambiguation, short-ID resolution, and scoped flags."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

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


class UniversalEntityResolutionTests(unittest.TestCase):
    def test_entity_id_tail_strips_compound_prefixes(self) -> None:
        self.assertEqual(
            entity_id_tail("gemini:gemini::proj::notebooks/5f507e91-5791-4811-80ee-716232b35ff3"),
            "5f507e91-5791-4811-80ee-716232b35ff3",
        )
        self.assertEqual(
            entity_id_tail("chatgpt:chatgpt::proj::g-p-6a0653a6976c81918a4baaffdbbb2ce1"),
            "g-p-6a0653a6976c81918a4baaffdbbb2ce1",
        )
        self.assertEqual(entity_id_tail("chatgpt:main"), "chatgpt:main")

    def test_disambiguation_unique_cross_account_and_same_account_extension(self) -> None:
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

        # Unique name: plain token, no -a: or ID suffix.
        u_meta = meta[items[0].id]
        self.assertFalse(u_meta.dup_global)
        self.assertFalse(u_meta.dup_same_account)
        self.assertEqual(format_entity_token("Unique", "a:main", u_meta), "`Unique`")
        self.assertEqual(format_entity_detail("a:main", "main", u_meta, multi_acc=False), "")
        self.assertEqual(format_entity_detail("a:main", "main", u_meta, multi_acc=True), "main")

        # Cross-account duplicate: name + -a:<account>, clean detail without raw UUID.
        g_meta = meta[items[1].id]
        self.assertTrue(g_meta.dup_global)
        self.assertFalse(g_meta.dup_same_account)
        self.assertEqual(
            format_entity_token("Bilgisayar Bilimleri", "gemini:g", g_meta),
            "`Bilgisayar Bilimleri` -a:gemini:g",
        )
        self.assertEqual(
            format_entity_detail("gemini:g", "gemini:g", g_meta, multi_acc=True),
            "gemini:g",
        )

        # Same-account duplicate with identical last-6 suffix -> auto-extended unique suffix.
        d1 = meta[items[3].id]
        d2 = meta[items[4].id]
        self.assertTrue(d1.dup_same_account)
        self.assertTrue(d2.dup_same_account)
        self.assertNotEqual(d1.short_suffix, d2.short_suffix)
        self.assertTrue(len(d1.short_suffix) > 6)
        self.assertIn("…", format_entity_detail("chatgpt:c", "c", d1, multi_acc=False))
        self.assertEqual(format_entity_token("Dup", "chatgpt:c", d1), f"`{d1.short_suffix}`")

    def test_resolve_single_entity_handles_name_id_suffix_scope_and_ambiguity(self) -> None:
        items = [
            SimpleNamespace(
                id="gemini:g::proj::notebooks/abc-11112222",
                name="Bilgisayar Bilimleri",
                account_key="gemini:g",
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-xyz-99998888",
                name="Bilgisayar Bilimleri",
                account_key="chatgpt:c",
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-aaa-12345678",
                name="Work Notes",
                account_key="chatgpt:c",
            ),
            SimpleNamespace(
                id="chatgpt:c::proj::g-p-bbb-87654321",
                name="Work Notes",
                account_key="chatgpt:c",
            ),
        ]

        # Ambiguous across accounts without -a:
        m, amb = resolve_single_entity(
            items,
            "Bilgisayar Bilimleri",
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertIsNone(m)
        self.assertEqual(len(amb), 2)
        err = format_ambiguous_message(
            "Bilgisayar Bilimleri",
            amb,
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertIn("-a:gemini:g", err)
        self.assertIn("-a:chatgpt:c", err)

        # Disambiguated with -a:
        m, amb = resolve_single_entity(
            items,
            "Bilgisayar Bilimleri",
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
            account_q="gemini:g",
        )
        self.assertIs(m, items[0])
        self.assertEqual(amb, [])

        # Disambiguated with short ID suffix (with or without leading ellipsis).
        m, amb = resolve_single_entity(
            items,
            "…654321",
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertIs(m, items[3])
        self.assertEqual(amb, [])

        # Same-account ambiguity lists short ID suffixes.
        m, amb = resolve_single_entity(
            items,
            "Work Notes",
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertIsNone(m)
        self.assertEqual(len(amb), 2)
        err2 = format_ambiguous_message(
            "Work Notes",
            amb,
            id_fn=lambda p: p.id,
            name_fn=lambda p: p.name,
            account_fn=lambda p: p.account_key,
        )
        self.assertIn("345678", err2)
        self.assertIn("654321", err2)

    def test_flag_sets_exclude_project_flags_on_project_commands_and_quote_spaces(self) -> None:
        self.assertEqual(format_flag_value("gemini:gemini"), "gemini:gemini")
        self.assertEqual(format_flag_value("my work"), '"my work"')

        proj_names = {s.name for s in COMMAND_FLAGS["project-details"]}
        self.assertEqual(proj_names, {"wp", "a"})
        self.assertNotIn("np", proj_names)
        self.assertNotIn("p", proj_names)

        chat_names = {s.name for s in COMMAND_FLAGS["chat-open"]}
        self.assertEqual(chat_names, {"np", "p", "wp", "a"})

        acc_names = {s.name for s in COMMAND_FLAGS["account-verify"]}
        self.assertEqual(acc_names, {"wp"})

        parsed = parse_flags_for_command("project-chat-open", ["Work", "-a:my work", "Chat One"])
        self.assertEqual(parsed.get("a"), "my work")
        self.assertEqual(parsed.positional, ["Work", "Chat One"])
        self.assertEqual(
            parsed.format_prefix(COMMAND_FLAGS["project-chat-open"]),
            '-a:"my work" ',
        )

        # Position independence: flag at end produces identical parse.
        parsed_end = parse_command_flags(
            ["Work", "Chat One", "-a:my work"], COMMAND_FLAGS["project-chat-open"]
        )
        self.assertEqual(parsed_end.get("a"), "my work")
        self.assertEqual(parsed_end.positional, ["Work", "Chat One"])

        # Search matches ID tail cleanly.
        self.assertTrue(
            entity_matches_query(
                "b35ff3",
                entity_id="gemini:gemini::proj::notebooks/5f507e91-716232b35ff3",
                name="Bilgisayar Bilimleri",
            )
        )


class UniversalSlashPickerTests(unittest.IsolatedAsyncioTestCase):
    async def test_flag_menu_and_auto_quoting_in_slash_picker(self) -> None:
        from tui.commands.completer.tags import build_slash_picker

        accounts = [
            SimpleNamespace(key="gemini:gemini", provider="gemini", label="Gemini", enabled=True),
            SimpleNamespace(key="chatgpt:my work", provider="chatgpt", label="Work", enabled=True),
        ]
        projects = [
            SimpleNamespace(
                id="gemini:gemini::proj::notebooks/5f507e91-716232b35ff3",
                name="Bilgisayar Bilimleri",
                account_key="gemini:gemini",
            ),
            SimpleNamespace(
                id="chatgpt:my work::proj::g-p-6a0653-eab3ad6",
                name="Bilgisayar Bilimleri",
                account_key="chatgpt:my work",
            ),
            SimpleNamespace(
                id="chatgpt:my work::proj::g-p-aaa-11112222",
                name="Work Notes",
                account_key="chatgpt:my work",
            ),
            SimpleNamespace(
                id="chatgpt:my work::proj::g-p-bbb-33334444",
                name="Work Notes",
                account_key="chatgpt:my work",
            ),
        ]

        class _Cache:
            async def get_accounts(self, _b: object, **_kw: object) -> list[SimpleNamespace]:
                return accounts

            async def get_all_projects(self, _b: object, **_kw: object) -> list[SimpleNamespace]:
                return projects

            async def get_projects(
                self, _b: object, ak: str, **_kw: object
            ) -> list[SimpleNamespace]:
                return [p for p in projects if p.account_key == ak]

        class _Lang:
            def t(self, key: str, **_kw: object) -> str:
                return key

        app = SimpleNamespace(
            backend=object(),
            completion_cache=_Cache(),
            lang=_Lang(),
            workspace=SimpleNamespace(
                focused=SimpleNamespace(account_key="chatgpt:my work", chat_id=None)
            ),
            capabilities_for=lambda _ak: None,
            shortcuts=SimpleNamespace(key_for=lambda _name: ""),
        )

        # Bare `-` on project command lists only -wp: and -a: (no -np / -p:).
        flag_menu = await build_slash_picker(app, "/project-details -", len("/project-details -"))  # type: ignore[arg-type]
        assert flag_menu is not None
        self.assertEqual([o.label for o in flag_menu.items], ["-wp:", "-a:"])

        # `-a:` quotes account keys containing spaces and leaves plain keys unquoted.
        acc_menu = await build_slash_picker(
            app, "/project-details -a:", len("/project-details -a:")
        )  # type: ignore[arg-type]
        assert acc_menu is not None
        self.assertEqual(
            [o.label for o in acc_menu.items],
            ["-a:gemini:gemini", '-a:"chatgpt:my work"'],
        )

        # `-p:` on chat-open uses short ID suffix for same-account duplicates and hides raw UUIDs.
        p_menu = await build_slash_picker(app, "/chat-open -p:", len("/chat-open -p:"))  # type: ignore[arg-type]
        assert p_menu is not None
        payloads = [o.payload for o in p_menu.items]
        self.assertTrue(any('-p:"Bilgisayar Bilimleri"' in pl for pl in payloads))
        self.assertTrue(any("-p:112222" in pl for pl in payloads))
        self.assertTrue(any("-p:334444" in pl for pl in payloads))
        for opt in p_menu.items:
            self.assertNotIn("::proj::", opt.detail)

        # Cross-account duplicate emits -a:<account>; same-account duplicate emits short ID suffix.
        proj_picker = await build_slash_picker(app, "/project-details ", len("/project-details "))  # type: ignore[arg-type]
        assert proj_picker is not None
        by_id = {o.id: o for o in proj_picker.items}
        self.assertEqual(
            by_id[projects[0].id].payload,
            "/project-details `Bilgisayar Bilimleri` -a:gemini:gemini",
        )
        self.assertEqual(
            by_id[projects[1].id].payload,
            '/project-details `Bilgisayar Bilimleri` -a:"chatgpt:my work"',
        )
        self.assertEqual(by_id[projects[2].id].payload, "/project-details `112222`")
        self.assertIn("…112222", by_id[projects[2].id].detail)
        for opt in proj_picker.items:
            self.assertNotIn("::proj::", opt.detail)


if __name__ == "__main__":
    unittest.main()
