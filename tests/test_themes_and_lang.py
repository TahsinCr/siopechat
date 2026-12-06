"""Tests for extensible JSON theme packs and lazy dynamic locale discovery."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from siopechat_backend import SiopeBackend

from tests.fakes import FakeProviderRegistry
from tui.app import SiopeApp
from tui.lang import available_locales, detect_system_locale, load_language_checked
from tui.theme import (
    DEFAULT_THEME,
    available_theme_names,
    hex_to_rgb,
    load_theme,
    rgb_hex,
    theme_label,
)


class ThemeAndLangPacksTests(unittest.IsolatedAsyncioTestCase):
    def test_all_builtin_json_themes_load_without_errors(self) -> None:
        names = available_theme_names()
        self.assertEqual(names[0], DEFAULT_THEME)
        self.assertEqual(
            set(names),
            {
                "amethyst",
                "amethyst-obsidian",
                "amethyst-clear",
                "original",
                "neon",
                "cyber",
                "sunset",
                "serika",
                "amber",
            },
        )
        for name in names:
            theme, err = load_theme(name)
            self.assertIsNone(err, msg=f"Theme {name} returned error: {err}")
            self.assertEqual(theme.name, name)
            self.assertEqual(theme_label(name), theme.label)
            self.assertTrue(rgb_hex(theme.accent).startswith("#"))
            self.assertEqual(hex_to_rgb("#fff"), (255, 255, 255))

    def test_dynamic_discovery_is_lazy_and_reads_theme_labels_from_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            themes_dir = Path(tmp) / "themes"
            lang_dir = Path(tmp) / "lang"
            themes_dir.mkdir()
            lang_dir.mkdir()
            (themes_dir / "ocean.json").write_text(
                '{"label": "Ocean Deep Custom"}\n', encoding="utf-8"
            )
            (lang_dir / "fr.json").write_text('{"ui": {}}\n', encoding="utf-8")

            with patch.object(
                Path, "read_bytes", side_effect=AssertionError("read_bytes called during scan")
            ):
                themes = available_theme_names(extra_dirs=(themes_dir,))
                locales = available_locales(extra_dirs=(lang_dir,))

            self.assertIn("ocean", themes)
            self.assertIn("fr", locales)
            self.assertEqual(locales[0], "en")
            self.assertEqual(theme_label("ocean", extra_dirs=(themes_dir,)), "Ocean Deep Custom")

    def test_partial_lang_pack_falls_back_to_english_without_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lang_dir = Path(tmp) / "lang"
            lang_dir.mkdir()
            (lang_dir / "fr.json").write_text(
                '{"ui": {"thinking": "Réflexion"}, "commands": {"help": {"desc": "Aide"}}}\n',
                encoding="utf-8",
            )
            bundle, err = load_language_checked("fr", extra_dirs=(lang_dir,))
            self.assertIsNone(err)
            self.assertEqual(bundle.locale, "fr")
            self.assertEqual(bundle.t("thinking"), "Réflexion")
            # Missing key falls back cleanly to English without raising an error
            en_bundle, _ = load_language_checked("en")
            self.assertEqual(bundle.t("composer_placeholder"), en_bundle.t("composer_placeholder"))
            self.assertEqual(bundle.cmd("help").desc, "Aide")
            self.assertEqual(bundle.cmd("theme").desc, en_bundle.cmd("theme").desc)

    def test_partial_theme_pack_inherits_defaults_and_preserves_extra_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            themes_dir = Path(tmp) / "themes"
            themes_dir.mkdir()
            (themes_dir / "emerald.json").write_text(
                '{"schema_version": 1, "label": "Emerald", '
                '"colors": {"accent": "#10b981"}, '
                '"icons": {"prompt": ">"}}\n',
                encoding="utf-8",
            )
            default_theme, _ = load_theme(DEFAULT_THEME)
            theme, err = load_theme("emerald", extra_dirs=(themes_dir,))
            self.assertIsNone(err)
            self.assertEqual(theme.label, "Emerald")
            self.assertEqual(theme.accent, (16, 185, 129))
            self.assertEqual(theme.text, default_theme.text)
            self.assertEqual(theme.extra.get("icons"), {"prompt": ">"})

    async def test_malformed_lang_and_theme_show_toast_notifications(self) -> None:
        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                custom_themes = backend.paths.config_dir / "themes"
                custom_langs = backend.paths.config_dir / "lang"
                custom_themes.mkdir(parents=True, exist_ok=True)
                custom_langs.mkdir(parents=True, exist_ok=True)
                (custom_themes / "broken_hex.json").write_text(
                    '{"colors": {"accent": "not-a-hex"}}\n', encoding="utf-8"
                )
                (custom_langs / "bad_json.json").write_text("{broken json", encoding="utf-8")
                (custom_langs / "bad_schema.json").write_text('{"ui": 123}\n', encoding="utf-8")

                app = SiopeApp(backend)
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    initial_locale = app.lang.locale

                    await app.set_language("bad_json")
                    self.assertIn("bad_json", str(app.status_bar._toast))
                    self.assertEqual(app.lang.locale, initial_locale)

                    await app.set_language("bad_schema")
                    self.assertIn("bad_schema", str(app.status_bar._toast))

                    await app.set_theme_name("broken_hex")
                    self.assertIn("broken_hex", str(app.status_bar._toast))
                    self.assertEqual(app.app_theme.name, DEFAULT_THEME)

                # Startup also surfaces toast when configured language file has bad format
                await backend.settings.update(language="bad_json")
                app2 = SiopeApp(backend)
                async with app2.run_test(size=(120, 36)) as pilot:
                    await pilot.pause()
                    self.assertIn("bad_json", str(app2.status_bar._toast))

    async def test_first_run_os_locale_detection_runs_once_cross_platform(self) -> None:
        with patch.dict("os.environ", {"LC_ALL": "tr_TR.UTF-8"}, clear=True):
            self.assertEqual(detect_system_locale(platform="linux"), "tr")
        with patch.dict("os.environ", {"LC_ALL": "", "LANG": "ru_RU.UTF-8"}, clear=True):
            self.assertEqual(detect_system_locale(platform="darwin"), "ru")
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("locale.getlocale", return_value=("Turkish_Turkey", "1254")),
        ):
            self.assertEqual(detect_system_locale(platform="win32"), "tr")
        with (
            patch.dict("os.environ", {"LANG": "de_DE.UTF-8"}, clear=True),
            patch("locale.getlocale", return_value=("de_DE", "UTF-8")),
        ):
            self.assertEqual(detect_system_locale(platform="linux"), "en")

        registry = FakeProviderRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            async with SiopeBackend.open(tmp, provider_factory=registry) as backend:
                with patch("tui.app.detect_system_locale", return_value="ru"):
                    app = SiopeApp(backend)
                    async with app.run_test(size=(120, 36)) as pilot:
                        await pilot.pause()
                        self.assertEqual(app.lang.locale, "ru")
                        self.assertTrue(backend.settings.get().extra.get("language_initialized"))
                        await app.set_language("tr")

                # Subsequent launch keeps user's manual selection even if OS locale differs
                with patch("tui.app.detect_system_locale", return_value="en") as mock_detect:
                    app2 = SiopeApp(backend)
                    async with app2.run_test(size=(120, 36)) as pilot:
                        await pilot.pause()
                        self.assertEqual(app2.lang.locale, "tr")
                        mock_detect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
