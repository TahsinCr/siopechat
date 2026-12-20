"""Tests for extensible JSON theme packs and lazy dynamic locale discovery."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import orjson

from tests.fakes import open_fake_backend
from tui.app import SiopeApp
from tui.lang import available_locales, detect_system_locale, load_language_checked, locale_label
from tui.theme import (
    DEFAULT_THEME,
    available_theme_names,
    hex_to_rgb,
    load_theme,
    rgb_hex,
    theme_label,
)
from tui.tui_config import TuiConfigStore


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
            (lang_dir / "eo.json").write_text('{"ui": {}}\n', encoding="utf-8")

            with patch.object(
                Path, "read_bytes", side_effect=AssertionError("read_bytes called during scan")
            ):
                themes = available_theme_names(extra_dirs=(themes_dir,))
                locales = available_locales(extra_dirs=(lang_dir,))

            self.assertIn("ocean", themes)
            self.assertIn("eo", locales)
            self.assertEqual(locales[0], "en")
            self.assertEqual(theme_label("ocean", extra_dirs=(themes_dir,)), "Ocean Deep Custom")

    def test_all_builtin_language_packs_have_full_parity_and_placeholders(self) -> None:
        expected_locales = (
            "en",
            "tr",
            "ru",
            "zh",
            "zh-tw",
            "es",
            "de",
            "fr",
            "pt",
            "ja",
            "ko",
            "it",
            "pl",
            "uk",
            "id",
            "nl",
            "vi",
            "sv",
            "cs",
            "ro",
            "hu",
            "fi",
            "az",
            "tk",
        )
        discovered = available_locales()
        self.assertEqual(set(discovered), set(expected_locales))

        lang_dir = Path(__file__).resolve().parents[1] / "src" / "tui" / "lang"
        en_raw = orjson.loads((lang_dir / "en.json").read_bytes())
        en_ui: dict[str, str] = en_raw["ui"]
        en_cmds: dict[str, dict[str, object]] = en_raw["commands"]
        placeholder_re = re.compile(r"\{([a-zA-Z0-9_]+)\}")

        for code in expected_locales:
            bundle, err = load_language_checked(code)
            self.assertIsNone(err, msg=f"Locale {code} failed to load: {err}")
            self.assertEqual(bundle.locale, code)
            self.assertNotEqual(locale_label(code), code.upper())

            raw = orjson.loads((lang_dir / f"{code}.json").read_bytes())
            self.assertEqual(
                set(raw["ui"].keys()), set(en_ui.keys()), msg=f"{code} ui key mismatch"
            )
            self.assertEqual(
                set(raw["commands"].keys()),
                set(en_cmds.keys()),
                msg=f"{code} commands key mismatch",
            )
            for ui_key, en_val in en_ui.items():
                loc_val = raw["ui"][ui_key]
                self.assertTrue(loc_val.strip(), msg=f"{code}.ui.{ui_key} is empty")
                self.assertEqual(
                    set(placeholder_re.findall(loc_val)),
                    set(placeholder_re.findall(en_val)),
                    msg=f"{code}.ui.{ui_key} placeholder mismatch",
                )

        for env_val, expected in (
            ("zh_CN.UTF-8", "zh"),
            ("zh_TW.UTF-8", "zh-tw"),
            ("zh_HK.UTF-8", "zh-tw"),
            ("zh-Hant", "zh-tw"),
            ("es_ES.UTF-8", "es"),
            ("de_DE.UTF-8", "de"),
            ("fr_FR.UTF-8", "fr"),
            ("pt_BR.UTF-8", "pt"),
            ("ja_JP.UTF-8", "ja"),
            ("ko_KR.UTF-8", "ko"),
            ("it_IT.UTF-8", "it"),
            ("pl_PL.UTF-8", "pl"),
            ("uk_UA.UTF-8", "uk"),
            ("id_ID.UTF-8", "id"),
            ("nl_NL.UTF-8", "nl"),
            ("vi_VN.UTF-8", "vi"),
            ("sv_SE.UTF-8", "sv"),
            ("cs_CZ.UTF-8", "cs"),
            ("ro_RO.UTF-8", "ro"),
            ("hu_HU.UTF-8", "hu"),
            ("fi_FI.UTF-8", "fi"),
        ):
            with patch.dict("os.environ", {"LC_ALL": env_val}, clear=True):
                self.assertEqual(detect_system_locale(available=expected_locales), expected)

        zh_bundle, zh_err = load_language_checked("zh")
        zh_tw_bundle, zh_tw_err = load_language_checked("zh_TW")
        self.assertIsNone(zh_err)
        self.assertIsNone(zh_tw_err)
        self.assertEqual(zh_tw_bundle.locale, "zh-tw")
        self.assertNotEqual(zh_tw_bundle.t("welcome_subtitle"), zh_bundle.t("welcome_subtitle"))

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
        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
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
                store = TuiConfigStore(backend.paths.config_dir)
                cfg = store.load()
                cfg.language = "bad_json"
                store.save(cfg)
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
            patch("ctypes.windll", create=True) as mock_windll,
            patch("locale.getlocale", return_value=("Turkish_Turkey", "1254")),
        ):
            mock_windll.kernel32.GetUserDefaultUILanguage.side_effect = OSError("unavailable")
            self.assertEqual(detect_system_locale(platform="win32"), "tr")
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("ctypes.windll", create=True) as mock_windll,
            patch("locale.getlocale", return_value=("English_United States", "1252")),
        ):
            mock_windll.kernel32.GetUserDefaultUILanguage.return_value = 1055  # tr_TR
            self.assertEqual(detect_system_locale(platform="win32"), "tr")
        with (
            patch.dict("os.environ", {"LANG": "de_DE.UTF-8"}, clear=True),
            patch("locale.getlocale", return_value=("de_DE", "UTF-8")),
        ):
            self.assertEqual(detect_system_locale(platform="linux"), "en")

        with tempfile.TemporaryDirectory() as tmp:
            async with open_fake_backend(tmp) as backend:
                with patch("tui.app.detect_system_locale", return_value="ru"):
                    app = SiopeApp(backend)
                    async with app.run_test(size=(120, 36)) as pilot:
                        await pilot.pause()
                        self.assertEqual(app.lang.locale, "ru")
                        self.assertTrue(
                            TuiConfigStore(backend.paths.config_dir).load().language_initialized
                        )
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
