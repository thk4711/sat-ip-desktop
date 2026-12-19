from datetime import datetime
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from satip_desktop.appearance import apply_appearance
from satip_desktop.epg import ProgrammeGuide
from satip_desktop.guide_dialog import GuideDialog


APP = QApplication.instance() or QApplication([])


class GuideDialogTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 27, 19, 30).timestamp()
        self.guide = ProgrammeGuide()
        self.catalogue = [
            ("a" * 32, "Das Erste HD"),
            ("b" * 32, "ZDF HD"),
            ("c" * 32, "arte HD"),
        ]
        self.guide.cache = {
            "a" * 32: [
                {
                    "start": self.now - 900,
                    "stop": self.now + 900,
                    "title": "<b>Tagesschau</b>",
                    "subtitle": "Abendausgabe",
                    "summary": "Headlines from Germany and abroad.",
                    "description": "Full evening news report covering international events.",
                    "genre": [0x20],
                },
                {
                    "start": self.now + 900,
                    "stop": self.now + 6300,
                    "title": "Tatort",
                    "subtitle": "Berlin",
                    "description": "A detective investigates a crime in the Alps.",
                    "genre": [0x11],
                },
            ],
            "b" * 32: [
                {
                    "start": self.now - 600,
                    "stop": self.now + 1800,
                    "title": "heute journal",
                    "description": "Evening news magazine with live interviews.",
                    "genre": [0x22],
                },
                {
                    "start": self.now + 1800,
                    "stop": self.now + 5400,
                    "title": "Sportschau",
                    "description": "Football highlights from the Bundesliga.",
                    "genre": [0x43],
                },
            ],
            "c" * 32: [],
        }
        self.tuned = []
        self.dialog = GuideDialog(
            self.guide, self.catalogue, active_channel="a" * 32, clock=lambda: self.now
        )
        self.dialog.tune_requested.connect(self.tuned.append)
        self.dialog.open_for_channel("a" * 32)
        APP.processEvents()

    def tearDown(self):
        self.dialog.close()
        self.guide.close()
        APP.processEvents()

    def test_details_pane_shows_full_plain_text_synopsis_genres_and_watch_state(self):
        details = self.dialog.details
        self.assertEqual(details.title_label.text(), "<b>Tagesschau</b>")
        self.assertEqual(details.subtitle_label.text(), "Abendausgabe")
        self.assertTrue(details.live_badge.isVisible())
        self.assertTrue(details.progress.isVisible())
        self.assertEqual([b.text() for b in details.genre_badges], ["News / Current Affairs"])
        self.assertIn("Headlines from Germany", details.synopsis.toPlainText())
        self.assertIn("Full evening news report", details.synopsis.toPlainText())
        self.assertEqual(details.watch_button.text(), "Watching")
        self.assertFalse(details.watch_button.isEnabled())

        # Selecting another channel enables Watch and clicking tunes without closing the dialog.
        self.dialog.timeline.select_channel("b" * 32)
        self.assertEqual(details.title_label.text(), "heute journal")
        self.assertEqual(details.watch_button.text(), "Watch")
        self.assertTrue(details.watch_button.isEnabled())
        details.watch_button.click()
        self.assertEqual(self.tuned, ["b" * 32])
        self.assertTrue(self.dialog.isVisible())

    def test_timeline_keyboard_navigation_and_enter_tunes(self):
        timeline = self.dialog.timeline
        timeline.setFocus()
        APP.processEvents()
        QTest.keyClick(timeline, Qt.Key.Key_Right)
        self.assertEqual(self.dialog.details.title_label.text(), "Tatort")
        self.assertFalse(self.dialog.details.live_badge.isVisible())
        self.assertEqual([b.text() for b in self.dialog.details.genre_badges], ["Detective / Thriller"])

        QTest.keyClick(timeline, Qt.Key.Key_Down)
        self.assertEqual(timeline.selected_channel, "b" * 32)
        QTest.keyClick(timeline, Qt.Key.Key_Return)
        self.assertEqual(self.tuned, ["b" * 32])
        self.assertTrue(self.dialog.isVisible())

    def test_search_and_genre_filter_switch_views_and_tune_on_activate(self):
        self.assertEqual(self.dialog.stack.currentIndex(), 0)
        self.dialog.search.setText("Alps")
        self.assertEqual(self.dialog.stack.currentIndex(), 1)
        self.assertTrue(self.dialog.time_controls.isHidden())
        self.assertEqual(self.dialog.results_list.count(), 1)
        self.assertEqual(self.dialog.details.title_label.text(), "Tatort")

        # Double-clicking / activating a search result tunes while keeping the guide open.
        self.dialog._on_search_activated(self.dialog.results_list.item(0))
        self.assertEqual(self.tuned, ["a" * 32])
        self.assertTrue(self.dialog.isVisible())

        # Clearing search restores timeline; selecting Sports genre filters to Sportschau.
        self.dialog.search.clear()
        self.assertEqual(self.dialog.stack.currentIndex(), 0)
        sports_index = self.dialog.genre_filter.findData(0x4)
        self.assertGreater(sports_index, 0)
        self.dialog.genre_filter.setCurrentIndex(sports_index)
        self.assertEqual(self.dialog.stack.currentIndex(), 1)
        self.assertEqual(self.dialog.results_list.count(), 1)
        self.assertEqual(self.dialog.details.title_label.text(), "Sportschau")

    def test_time_jumps_and_live_refresh_preserve_selection(self):
        timeline = self.dialog.timeline
        self.dialog.jump_to_now()
        now_scroll = timeline.horizontalScrollBar().value()
        self.dialog.jump_to_tomorrow()
        tomorrow_scroll = timeline.horizontalScrollBar().value()
        self.assertGreater(tomorrow_scroll, now_scroll)
        self.dialog.earlier_button.click()
        self.assertLess(timeline.horizontalScrollBar().value(), tomorrow_scroll)

        # Select Tatort, then simulate background EPG arrival for arte HD: selection stays on Tatort.
        self.dialog.jump_to_now()
        timeline.setFocus()
        QTest.keyClick(timeline, Qt.Key.Key_Right)
        self.assertEqual(self.dialog.details.title_label.text(), "Tatort")
        self.guide.cache["c" * 32] = [
            {"start": self.now - 100, "stop": self.now + 1800, "title": "Tracks", "description": "Music magazine."}
        ]
        self.guide.catalogue_changed.emit()
        APP.processEvents()
        self.assertEqual(self.dialog.details.title_label.text(), "Tatort")

    def test_typing_g_in_search_does_not_close_guide_but_g_outside_closes(self):
        self.dialog.search.setFocus()
        APP.processEvents()
        QTest.keyClick(self.dialog.search, Qt.Key.Key_G)
        self.assertTrue(self.dialog.isVisible())
        self.assertEqual(self.dialog.search.text(), "g")

        # Escape with text in search clears the search box first.
        QTest.keyClick(self.dialog.search, Qt.Key.Key_Escape)
        self.assertTrue(self.dialog.isVisible())
        self.assertEqual(self.dialog.search.text(), "")

        # G with timeline focus closes the guide.
        self.dialog.timeline.setFocus()
        APP.processEvents()
        QTest.keyClick(self.dialog.timeline, Qt.Key.Key_G)
        self.assertFalse(self.dialog.isVisible())

    def test_timeline_renders_cleanly_in_light_and_dark_themes_and_channel_click_tunes(self):
        original_palette = APP.palette()
        original_stylesheet = APP.styleSheet()
        apply_appearance(APP)
        try:
            for scheme in (Qt.ColorScheme.Light, Qt.ColorScheme.Dark):
                APP.styleHints().colorSchemeChanged.emit(scheme)
                APP.processEvents()
                pixmap = self.dialog.grab()
                self.assertFalse(pixmap.isNull())
                self.assertGreater(pixmap.width(), 0)
            # Double-clicking the second channel row in the sticky channel column tunes ZDF HD.
            y = self.dialog.timeline.HEADER_HEIGHT + self.dialog.timeline.ROW_HEIGHT + 10
            QTest.mouseDClick(self.dialog.timeline.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(40, y))
            self.assertEqual(self.tuned, ["b" * 32])
        finally:
            APP.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Unknown)
            APP.setPalette(original_palette)
            APP.setStyleSheet(original_stylesheet)

    def test_refresh_button_triggers_guide_sweep(self):
        self.guide.request_refresh = Mock()
        self.dialog.refresh_button.click()
        self.guide.request_refresh.assert_called_once_with()
