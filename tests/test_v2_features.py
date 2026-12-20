"""Focused unit tests for SiopeChat v2 integration features."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from legacy_migrate import migrate_tui_config_once
from tui.commands.flags import parse_flags_for_command
from tui.commands.registry import split_command_args
from tui.datetime_fmt import format_timestamp
from tui.lang import load_language_checked
from tui.mascot import MascotRenderer
from tui.state import PaneState
from tui.theme import load_theme
from tui.tui_config import TuiConfigStore
from tui.widgets.chat_renderer import build_welcome_lines
from tui.widgets.status_bar import StatusBarWidget


class V2FeaturesTests(unittest.TestCase):
    def test_legacy_migrate_fast_path_and_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp)
            # No config.json -> fast-path False
            self.assertFalse(migrate_tui_config_once(cfg_dir))
            (cfg_dir / "config.json").write_text(
                json.dumps(
                    {
                        "language": "tr",
                        "extra": {"theme": "cyber", "show_thinking": True},
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(migrate_tui_config_once(cfg_dir))
            loaded = TuiConfigStore(cfg_dir).load()
            self.assertEqual(loaded.language, "tr")
            self.assertEqual(loaded.theme, "cyber")
            self.assertTrue(loaded.show_thinking)
            # Second call is fast-path False
            self.assertFalse(migrate_tui_config_once(cfg_dir))

    def test_short_and_long_flags_and_nested_quotes(self) -> None:
        tokens = split_command_args(
            'schedule-add "Sabah Özeti" --when:"0 9 * * *" -pr:`Bugünkü "önemli" maddeler` --missed:skip'
        )
        self.assertEqual(tokens[0], "schedule-add")
        parsed = parse_flags_for_command("schedule-add", tokens[1:])
        self.assertEqual(parsed.positional, ["Sabah Özeti"])
        self.assertEqual(parsed.get("w"), "0 9 * * *")
        self.assertEqual(parsed.get("pr"), 'Bugünkü "önemli" maddeler')
        self.assertEqual(parsed.get("ms"), "skip")
        chat_tokens = split_command_args('chat-open --account:acc1 --no-project "x chat\'i"')
        chat_parsed = parse_flags_for_command("chat-open", chat_tokens[1:])
        self.assertTrue(chat_parsed.has("np"))
        self.assertEqual(chat_parsed.get("a"), "acc1")
        self.assertEqual(chat_parsed.positional, ["x chat'i"])

    def test_datetime_formats(self) -> None:
        ts = 1_797_782_400.0
        self.assertTrue(format_timestamp(ts, "iso").endswith("Z"))
        self.assertIn(".", format_timestamp(ts, "dmy"))
        self.assertIn("/", format_timestamp(ts, "mdy"))
        self.assertEqual(format_timestamp(None, "24h"), "—")

    def test_welcome_update_priority_and_backend_version(self) -> None:
        theme, _ = load_theme("amethyst")
        lang, _ = load_language_checked("en")
        mascot = MascotRenderer()
        pane = PaneState(pane_id="p1", created_seq=1)

        both = "\n".join(
            t.plain
            for t in build_welcome_lines(
                pane,
                theme=theme,
                lang=lang,
                mascot=mascot,
                width=100,
                height=30,
                has_accounts=True,
                frame_idx=0,
                available_update_version="3.0.0",
                backend_version="2.0.0",
                backend_update_version="2.1.0",
            )
        )
        self.assertIn("backend v2.0.0", both)
        self.assertIn("!new v3.0.0", both)
        self.assertNotIn("backend !new v2.1.0", both)

        backend_only = "\n".join(
            t.plain
            for t in build_welcome_lines(
                pane,
                theme=theme,
                lang=lang,
                mascot=mascot,
                width=100,
                height=30,
                has_accounts=True,
                frame_idx=0,
                available_update_version=None,
                backend_version="2.0.0",
                backend_update_version="2.1.0",
            )
        )
        self.assertIn("backend !new v2.1.0", backend_only)

    def test_status_bar_daemon_indicators(self) -> None:
        theme, _ = load_theme("amethyst")
        lang, _ = load_language_checked("en")
        bar = StatusBarWidget(theme=theme, lang=lang)
        pane = PaneState(pane_id="p1", created_seq=1)
        captured: list[str] = []
        bar.update = lambda txt: captured.append(txt.plain)  # type: ignore[method-assign]
        bar.sync_status(pane, pane_count=1, focused_idx=1, width=80, daemon_state="active")
        bar.sync_status(pane, pane_count=1, focused_idx=1, width=80, daemon_state="sleep")
        bar.sync_status(pane, pane_count=1, focused_idx=1, width=80, daemon_state="updating")
        self.assertIn("●", captured[0])
        self.assertIn("○", captured[1])
        self.assertIn("●", captured[2])

    def test_zero_webaiprovider_references_in_src_and_tests(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        needle = "webaiprovider"
        offenders: list[str] = []
        for folder in (repo_root / "src", repo_root / "tests"):
            for path in sorted(folder.rglob("*.py")):
                text = path.read_text(encoding="utf-8")
                for lineno, line in enumerate(text.splitlines(), 1):
                    if needle in line and path.resolve() != Path(__file__).resolve():
                        offenders.append(f"{path.relative_to(repo_root)}:{lineno}: {line.strip()}")
        self.assertEqual(
            offenders, [], msg="Unexpected webaiprovider references:\n" + "\n".join(offenders)
        )


if __name__ == "__main__":
    unittest.main()
