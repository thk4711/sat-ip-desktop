from dataclasses import replace
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication, QLabel

from satip_desktop.backup import export_backup, load_backup
from satip_desktop.config import Preferences, load_preferences, save_preferences
from satip_desktop.dialogs import AboutDialog, ProgrammePopover, ShortcutsDialog
from satip_desktop.epg import ProgrammeGuide, genre_name, programme_text
from satip_desktop.guide_dialog import GuideDialog
from satip_desktop.i18n import (
    active_ui_language,
    install_translations,
    normalize_ui_language,
    remove_translations,
    resolve_ui_language,
    translations_directory,
)
from satip_desktop.languages import language_name
from satip_desktop.playback import format_audio_track, format_subtitle_track
from satip_desktop.preferences_pages import LanguagesPage, channel_count


APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


class I18nTests(unittest.TestCase):
    def tearDown(self):
        remove_translations(APP)

    def test_locale_resolution_and_normalization(self):
        self.assertEqual(normalize_ui_language("system"), "system")
        self.assertEqual(normalize_ui_language("DE-de"), "de")
        self.assertEqual(normalize_ui_language("en_US"), "en")
        with self.assertRaises(ValueError):
            normalize_ui_language("ja")

        self.assertEqual(resolve_ui_language("de", env={}), "de")
        self.assertEqual(resolve_ui_language("en", env={"SATIP_DESKTOP_LANGUAGE": "de_DE"}), "de")
        self.assertEqual(resolve_ui_language("system", env={}, system_locale=QLocale("de_DE")), "de")
        self.assertEqual(resolve_ui_language("system", env={}, system_locale=QLocale("en_GB")), "en")
        self.assertEqual(resolve_ui_language("system", env={}, system_locale=QLocale("fr_FR")), "en")

    def test_ui_language_preference_and_backup_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            pref_path = Path(directory) / "preferences.json"
            prefs = Preferences(ui_language="de")
            save_preferences(pref_path, prefs)
            loaded = load_preferences(pref_path)
            self.assertEqual(loaded.ui_language, "de")

            with self.assertRaises(ValueError):
                replace(prefs, ui_language="fr").validate()

            backup_path = Path(directory) / "backup.json"
            export_backup(backup_path, prefs, {}, [])
            restored = load_backup(backup_path)
            self.assertEqual(restored["preferences"].ui_language, "de")

    def test_translation_catalogs_exist_and_pass_check_script(self):
        tdir = translations_directory()
        for lang in ("en", "de"):
            self.assertTrue((tdir / f"satip_desktop_{lang}.ts").is_file())
            self.assertTrue((tdir / f"satip_desktop_{lang}.qm").is_file())
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/translations.py"), "check"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_german_and_english_translations_apply_across_ui(self):
        lang = install_translations(APP, "de", env={})
        self.assertEqual(lang, "de")
        self.assertEqual(active_ui_language(APP), "de")

        self.assertEqual(language_name("und"), "Unbekannt / nicht angegeben")
        self.assertEqual(channel_count(1), "1 Sender")
        self.assertEqual(channel_count(3), "3 Sender")
        self.assertEqual(genre_name(0x43), "Fußball")
        self.assertEqual(genre_name(0x10, major_only=True), "Spielfilm / Drama")
        self.assertEqual(
            programme_text([], 1000.0),
            ("Programminformationen nicht verfügbar", "Nächste Programminformationen nicht verfügbar"),
        )
        self.assertIn(
            "Audiodeskription",
            format_audio_track({"lang": "deu", "codec": "mp2", "channels": 2, "visual_impaired": True}),
        )
        self.assertIn(
            "Hörgeschädigte",
            format_subtitle_track({"lang": "deu", "codec": "dvb_subtitle", "hearing_impaired": True}),
        )

        about = AboutDialog()
        self.assertEqual(about.windowTitle(), "Über SAT-IP Desktop")
        self.assertEqual([about.tabs.tabText(i) for i in range(about.tabs.count())], ["Mitwirkende", "Rechtliches"])
        self.assertEqual(about.update_button.text(), "Nach Updates suchen")
        about.close()

        shortcuts = ShortcutsDialog()
        self.assertEqual(shortcuts.windowTitle(), "Tastenkürzel")
        labels = [w.text() for w in shortcuts.findChildren(QLabel)]
        self.assertIn("Wiedergabe", labels)
        self.assertIn("Vollbild umschalten", labels)
        shortcuts.close()

        popover = ProgrammePopover()
        self.assertEqual(popover.guide_button.text(), "TV-Programm öffnen…")
        popover.close()

        now = datetime(2026, 12, 19, 19, 30).timestamp()
        guide = ProgrammeGuide()
        guide_dlg = GuideDialog(guide, [("a" * 32, "Das Erste HD")], "a" * 32, clock=lambda: now)
        self.assertEqual(guide_dlg.windowTitle(), "TV-Programm – SAT-IP Desktop")
        self.assertEqual(guide_dlg.tonight_button.text(), "Heute Abend")
        self.assertEqual(guide_dlg.genre_filter.itemText(0), "Alle Genres")
        guide_dlg.close()

        # Switching back to English restores English strings.
        lang_en = install_translations(APP, "en", env={})
        self.assertEqual(lang_en, "en")
        self.assertEqual(channel_count(1), "1 channel")
        self.assertEqual(channel_count(2), "2 channels")
        self.assertEqual(genre_name(0x43), "Football")

    def test_languages_page_edits_and_saves_ui_language(self):
        save_audio = Mock(return_value=True)
        save_ui = Mock(return_value=True)
        page = LanguagesPage(Preferences(ui_language="system"), save_audio, save_ui_language=save_ui)
        self.assertFalse(page.dirty())
        self.assertEqual(page.ui_language_value(), "system")
        de_index = page.ui_language.findData("de")
        self.assertGreaterEqual(de_index, 0)
        page.ui_language.setCurrentIndex(de_index)
        self.assertTrue(page.ui_language_dirty())
        self.assertTrue(page.dirty())
        self.assertTrue(page.can_save())
        self.assertTrue(page.save())
        save_ui.assert_called_once_with("de")
        self.assertFalse(page.dirty())
        self.assertIn("Restart", page.status.text())
