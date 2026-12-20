import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt, QPointF, QPoint, QMimeData
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QToolButton

from satip_desktop.receiver_gui import ReceiverDialog, LocalSettingsDialog
from satip_desktop.config import Preferences
from satip_desktop.widgets import DragHandle


APP = QApplication.instance() or QApplication([])


class ReceiverDialogTests(unittest.TestCase):
    def test_preferences_pages_use_shared_heading_and_footer(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory, preferences=Preferences(), save_timeshift=Mock())
            self.assertFalse(hasattr(dialog, "tabs"))
            self.assertEqual(list(dialog.page_info), ["tuner", "channels", "languages", "playback", "timeshift", "logos"])
            for key in dialog.page_info:
                dialog.show_page(key)
                self.assertEqual(dialog.current_page(), key)
                self.assertEqual(dialog.heading.text(), dialog.page_info[key][1])
                self.assertEqual(dialog.navigation.currentRow(), dialog.pages.currentIndex())
                self.assertEqual(dialog.primary_button.text(),
                                 "Search" if key == "tuner" else
                                 "Save and Close" if key == "channels" else
                                 dialog.logos_page.primary_action_text() if key == "logos" else "Save")
            dialog.close()

    def test_preferences_groups_have_spacing_and_tuner_items_are_grouped_logically(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory, preferences=Preferences(), save_timeshift=Mock())
            self.assertGreaterEqual(dialog.connection_group.rows.spacing(), 8)
            self.assertGreaterEqual(dialog.connection_group.layout().spacing(), 8)
            self.assertGreaterEqual(dialog.tuner_group.rows.spacing(), 8)
            self.assertGreaterEqual(dialog.languages_page.layout().spacing(), 12)
            def row_titles(group):
                return [
                    group.rows.itemAt(i).widget().heading.text()
                    for i in range(group.rows.count())
                    if hasattr(group.rows.itemAt(i).widget(), "heading")
                ]
            self.assertEqual(
                row_titles(dialog.connection_group),
                ["Find a tuner", "Receiver", "Connect by address"],
            )
            self.assertEqual(
                row_titles(dialog.tuner_group),
                ["Satellite tuner", "Satellite input", "Satellite"],
            )
            dialog.close()

    def test_first_run_locks_steps_until_connection_scan_and_language_save(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory), running=True, source="")
            save = Mock(return_value=True)
            dialog = ReceiverDialog(backend, directory, first_run=True, save_languages=save)
            dialog.connect_backend = Mock()
            dialog.show()
            APP.processEvents()
            dialog.connect_backend.assert_not_called()
            self.assertEqual(list(dialog.page_info), ["tuner", "search", "languages", "channels"])
            self.assertFalse(dialog.primary_button.isEnabled())
            self.assertTrue(dialog.navigation.isHidden())
            for key in ("search", "languages", "channels"):
                dialog.show_page(key)
                self.assertEqual(dialog.current_page(), "tuner")
            dialog.tuners.addItem("Tuner", "tuner")
            dialog.primary_button.click()
            self.assertEqual(dialog.current_page(), "search")
            self.assertFalse(dialog.primary_button.isEnabled())
            entry = {"service_uuid": "tv", "name": "TV", "languages": ["deu"]}
            dialog.worker = Mock()
            dialog.completed("scan", [entry], "")
            self.assertEqual(dialog.current_page(), "search")
            self.assertEqual(dialog.scan_count.text(), "1 channel found")
            dialog.primary_button.click()
            self.assertEqual(dialog.current_page(), "languages")
            dialog.show_page("channels")
            self.assertEqual(dialog.current_page(), "languages")
            dialog.primary_button.click()
            save.assert_called_once_with(False, ["deu"])
            self.assertEqual(dialog.current_page(), "channels")
            self.assertFalse(dialog.primary_button.isEnabled())
            dialog.add_favourite(entry)
            self.assertTrue(dialog.primary_button.isEnabled())
            dialog.receiver.prepare = Mock()
            dialog.receiver.map_channels = Mock(return_value=[("uuid", "TV")])
            dialog.primary_button.click()
            dialog.worker.join(timeout=2)
            APP.processEvents()
            self.assertEqual(dialog.selected, [("uuid", "TV")])
            dialog.close()

    def test_first_run_cached_partial_results_do_not_unlock_languages(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "scan-results.json").write_text(json.dumps({"channels": [
                {"service_uuid": "tv", "name": "TV", "languages": ["deu"]}]}))
            dialog = self.connected_dialog(directory, first_run=True)
            self.assertEqual(len(dialog.candidates), 1)
            dialog.show_page("search")
            self.assertFalse(dialog.primary_button.isEnabled())
            dialog.show_page("languages")
            self.assertEqual(dialog.current_page(), "search")
            dialog.close()

    def test_first_run_cancelled_or_failed_scan_does_not_unlock_languages(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory, first_run=True)
            dialog.show_page("search")
            dialog.cancelled.set()
            dialog.worker = Mock()
            dialog.completed("scan", [{"service_uuid": "tv", "name": "TV"}], "")
            self.assertFalse(dialog.scan_complete)
            self.assertFalse(dialog.primary_button.isEnabled())
            self.assertIn("Search stopped", dialog.scan_count.text())
            dialog.cancelled.clear()
            dialog.worker = Mock()
            dialog.completed("scan", None, "Search failed")
            self.assertFalse(dialog.scan_complete)
            dialog.show_page("languages")
            self.assertEqual(dialog.current_page(), "search")
            self.assertEqual(dialog.status.text(), "Search failed")
            dialog.close()

    def test_first_run_failed_language_save_keeps_step_and_back_keeps_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            save = Mock(return_value=False)
            dialog = self.connected_dialog(directory, first_run=True, save_languages=save)
            dialog.show_channels([{ "service_uuid": "tv", "name": "TV", "languages": ["deu", "eng"]}])
            dialog.scan_complete = True
            dialog.show_page("languages")
            self.language_item(dialog.languages_page, "eng").setCheckState(Qt.CheckState.Checked)
            dialog.primary_button.click()
            self.assertEqual(dialog.current_page(), "languages")
            self.assertFalse(dialog.languages_committed)
            self.assertTrue(dialog.languages_page.dirty())
            dialog.go_back()
            self.assertEqual(dialog.current_page(), "search")
            dialog.primary_button.click()
            self.assertEqual(dialog.languages_page.selection(), (False, ["deu", "eng"]))
            dialog.close()

    def test_first_run_language_edits_relock_favourites_and_tuner_changes_relock_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory, first_run=True, save_languages=Mock(return_value=True))
            dialog.show_channels([{ "service_uuid": "tv", "name": "TV", "languages": ["deu", "eng"]}])
            dialog.scan_complete = True
            dialog.show_page("languages")
            dialog.primary_button.click()
            self.assertEqual(dialog.current_page(), "channels")
            dialog.go_back()
            self.language_item(dialog.languages_page, "eng").setCheckState(Qt.CheckState.Checked)
            self.assertFalse(dialog.languages_committed)
            dialog.show_page("channels")
            self.assertEqual(dialog.current_page(), "languages")
            dialog.show_page("tuner")
            dialog.receiver.prepare = Mock()
            dialog.position.setValue(2)
            if dialog.worker is not None:
                dialog.worker.join(timeout=2)
                APP.processEvents()
            self.assertFalse(dialog.scan_complete)
            dialog.show_page("search")
            self.assertFalse(dialog.primary_button.isEnabled())
            dialog.close()

    def test_pending_operation_blocks_keyboard_and_button_favourite_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.preview_dialog(directory)
            dialog.favourites.setCurrentRow(1)
            dialog.pending_operation = True
            dialog.move_selected_favourite(-1)
            dialog.remove_favourite("A")
            dialog.add_favourite({"service_uuid": "D", "name": "D"})
            self.assertEqual(dialog.favourite_order(), ["A", "B", "C"])
            dialog.pending_operation = False
            dialog.close()

    def test_favourites_keyboard_reorder_preserves_focus_and_stops_at_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.preview_dialog(directory)
            dialog.activateWindow()
            dialog.favourites.setFocus()
            dialog.favourites.setCurrentRow(1)
            QTest.keyClick(dialog.favourites, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
            self.assertEqual(dialog.favourite_order(), ["B", "A", "C"])
            self.assertEqual(dialog.favourites.currentRow(), 0)
            QTest.keyClick(dialog.favourites, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
            self.assertEqual(dialog.favourite_order(), ["B", "A", "C"])
            QTest.keyClick(dialog.favourites, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
            self.assertEqual(dialog.favourite_order(), ["A", "B", "C"])
            self.assertEqual(dialog.favourites.currentRow(), 1)
            self.assertIsNone(self.button(dialog.favourites, 1, "moveUp"))
            dialog.close()

    def test_demo_preferences_share_layout_and_save_from_footer(self):
        save = Mock(return_value=True)
        dialog = LocalSettingsDialog(Preferences(), save)
        self.assertEqual(dialog.current_page(), "timeshift")
        self.assertEqual(dialog.windowTitle(), "Preferences")
        dialog.timeshift_page.budget.setValue(8)
        dialog.primary_button.click()
        save.assert_called_once_with(True, 8)
        self.assertFalse(dialog.timeshift_page.dirty())
        dialog.close()

    def connected_dialog(self, directory, before_change=None, **kwargs):
        backend = Mock(directory=Path(directory), running=True, source="")
        (backend.directory / "source.json").write_text(json.dumps(
            {"frontend": "tuner", "name": "Saved tuner", "position": 1, "url": "http://receiver/desc.xml"}))
        return ReceiverDialog(backend, directory, source_ready=True, before_change=before_change, **kwargs)

    def test_time_shift_tab_defaults_limits_and_independent_save(self):
        with tempfile.TemporaryDirectory() as directory:
            save = Mock(return_value=True)
            guard = Mock()
            dialog = self.connected_dialog(directory, guard, preferences=Preferences(), save_timeshift=save)
            page = dialog.timeshift_page
            self.assertTrue(page.enabled.isChecked())
            self.assertEqual(page.budget.value(), 4)
            self.assertEqual((page.budget.minimum(), page.budget.maximum()), (1, 64))
            page.budget.setValue(16)
            page.enabled.setChecked(False)
            self.assertFalse(page.budget.isEnabled())
            page.save()
            save.assert_called_once_with(False, 16)
            guard.assert_not_called()
            self.assertFalse(page.dirty())
            self.assertIsNone(dialog.worker)
            self.assertIsNone(dialog.selected)
            dialog.close()

    def test_unsaved_time_shift_changes_can_cancel_close_or_be_discarded(self):
        with tempfile.TemporaryDirectory() as directory:
            save = Mock()
            dialog = self.connected_dialog(directory, preferences=Preferences(), save_timeshift=save)
            dialog.show()
            dialog.timeshift_page.budget.setValue(8)
            with patch("satip_desktop.receiver_gui.QMessageBox.question",
                       return_value=QMessageBox.StandardButton.Cancel):
                dialog.reject()
                self.assertTrue(dialog.isVisible())
            dialog.reject()
            self.assertFalse(dialog.isVisible())
            save.assert_not_called()

    def test_failed_time_shift_save_keeps_draft_and_shows_error(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory, preferences=Preferences(), save_timeshift=Mock(return_value=False))
            dialog.timeshift_page.budget.setValue(8)
            dialog.timeshift_page.save()
            self.assertTrue(dialog.timeshift_page.dirty())
            self.assertIn("Cannot save", dialog.timeshift_page.status.text())
            dialog.close()

    def test_open_connected_settings_does_not_rediscover_or_restart_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory)
            dialog.connect_backend = Mock()
            dialog.show()
            APP.processEvents()
            self.assertEqual(dialog.tuners.currentData(), "tuner")
            self.assertIsNone(dialog.worker)
            dialog.connect_backend.assert_not_called()
            dialog.backend.start.assert_not_called()
            dialog.close()

    def test_favourite_save_on_connected_source_skips_prepare_and_interrupt(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = Mock()
            dialog = self.connected_dialog(directory, guard)
            dialog.show_channels([{"service_uuid": "a", "name": "TV"}], ["a"])
            dialog.receiver.prepare = Mock()
            dialog.receiver.map_channels = Mock(return_value=[("uuid", "TV")])
            dialog.use_channels()
            dialog.worker.join(timeout=2)
            APP.processEvents()
            guard.assert_not_called()
            dialog.receiver.prepare.assert_not_called()
            self.assertTrue(dialog.receiver.map_channels.call_args.kwargs["playback_safe"])
            self.assertEqual(dialog.selected, [("uuid", "TV")])
            dialog.close()

    def test_scan_and_connect_wait_for_playback_gate_and_allow_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = Mock()
            dialog = self.connected_dialog(directory, guard)
            dialog.start_operation = Mock()
            dialog.scan()
            self.assertTrue(dialog.pending_operation)
            self.assertIsNone(dialog.worker)
            dialog.start_operation.assert_not_called()
            guard.call_args.args[1](False)
            self.assertFalse(dialog.pending_operation)
            dialog.connect_backend()
            guard.call_args.args[1](True)
            dialog.start_operation.assert_called_once()
            self.assertEqual(dialog.start_operation.call_args.args[0], "connect")
            dialog.close()

    def test_declined_tuner_change_restores_selection_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory, lambda _reason, approve: approve(False))
            dialog.receiver.prepare = Mock()
            dialog.receiver.remember = Mock()
            dialog.position.setValue(2)
            self.assertEqual(dialog.position.value(), 1)
            dialog.receiver.prepare.assert_not_called()
            dialog.receiver.remember.assert_not_called()
            dialog.close()

    def test_satellite_selector_tracks_diseqc_input_and_updates_search_heading(self):
        with tempfile.TemporaryDirectory() as directory:
            tables = Path(directory) / "tables"
            tables.mkdir()
            for name in ("Astra-1KR-19.2E", "Hotbird-13B-13.0E"):
                (tables / name).write_text("[S]\nDELIVERY_SYSTEM = DVBS\nFREQUENCY = 11494000\n"
                                          "POLARIZATION = HORIZONTAL\nSYMBOL_RATE = 22000000\n")
            backend = Mock(directory=Path(directory), running=True, source="")
            (backend.directory / "source.json").write_text(json.dumps({
                "frontend": "tuner", "name": "Tuner", "position": 1, "url": "http://receiver/desc.xml",
                "satellites": {"1": "19.2E", "2": "13.0E"},
            }))
            dialog = ReceiverDialog(backend, tables, first_run=True)
            dialog.tuners.addItem("Tuner", "tuner")
            self.assertEqual(dialog.satellite.currentData(), "19.2E")
            self.assertEqual(dialog.search_row.heading.text(), "Astra 19.2°E")
            dialog.position.setValue(2)
            self.assertEqual(dialog.satellite.currentData(), "13.0E")
            self.assertEqual(dialog.search_row.heading.text(), "Hotbird 13.0°E · Input 2")
            dialog.close()

    def test_playback_page_defaults_dirty_and_independent_save(self):
        with tempfile.TemporaryDirectory() as directory:
            save = Mock(return_value=True)
            dialog = self.connected_dialog(directory, preferences=Preferences(), save_playback=save)
            dialog.show_page("playback")
            page = dialog.playback_page
            self.assertFalse(page.dirty())
            page.hardware_decoding.setChecked(True)
            page.prefer_surround.setChecked(True)
            page.include_accessibility.setChecked(True)
            self.assertTrue(page.dirty())
            dialog.primary_button.click()
            save.assert_called_once_with(True, True, True)
            self.assertFalse(page.dirty())
            self.assertIn("Restart", page.status.text())
            dialog.close()

    def test_scan_mode_and_opt_in_parallel_tuner_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.connected_dialog(directory)
            self.assertEqual(dialog.scan_mode.currentData(), "full")
            self.assertTrue(dialog.scan_mode.isEnabled())
            self.assertTrue(dialog.parallel_row.isHidden())
            # Exposing a sibling frontend on the same receiver reveals the opt-in toggle (unchecked by default).
            dialog.receiver.devices = {
                "tuner": {"url": "http://receiver/desc.xml", "device_uuid": "dev-1"},
                "tuner-2": {"url": "http://receiver/desc.xml", "device_uuid": "dev-1"},
            }
            dialog.refresh_controls()
            self.assertFalse(dialog.parallel_row.isHidden())
            self.assertFalse(dialog.parallel_scan.isChecked())
            self.assertTrue(dialog.parallel_scan.isEnabled())
            dialog.scan_mode.setCurrentIndex(dialog.scan_mode.findData("quick"))
            dialog.parallel_scan.setChecked(True)
            dialog.receiver.scan = Mock(return_value=[])
            dialog.scan()
            dialog.worker.join(timeout=2)
            APP.processEvents()
            self.assertEqual(dialog.receiver.scan.call_args.kwargs["mode"], "quick")
            self.assertTrue(dialog.receiver.scan.call_args.kwargs["parallel"])
            dialog.close()

    def test_export_and_import_favourites_and_settings_in_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            save_lang = Mock(return_value=True)
            save_play = Mock(return_value=True)
            save_ts = Mock(return_value=True)
            prefs = Preferences(audio_languages=["eng"], prefer_surround=True, hardware_decoding=True, timeshift_gib=10)
            dialog = self.connected_dialog(directory, preferences=prefs, save_languages=save_lang,
                                           save_playback=save_play, save_timeshift=save_ts)
            c1 = {"service_uuid": "a" * 32, "name": "ARD HD", "languages": ["deu", "eng"], "satellite": "19.2E"}
            c2 = {"service_uuid": "b" * 32, "name": "ZDF HD", "languages": ["deu"], "satellite": "19.2E"}
            dialog.show_channels([c1, c2], [c2["service_uuid"], c1["service_uuid"]])
            backup_path = Path(directory) / "my-backup.json"
            self.assertTrue(dialog.export_backup_to(backup_path))
            self.assertTrue(backup_path.is_file())

            # Import into a fresh dialog with default preferences and empty favourites.
            dialog2 = self.connected_dialog(directory, preferences=Preferences(), save_languages=save_lang,
                                            save_playback=save_play, save_timeshift=save_ts)
            dialog2.show_channels([c1, c2], [])
            self.assertTrue(dialog2.import_backup_from(backup_path))
            self.assertEqual(dialog2.favourite_order(), [c2["service_uuid"], c1["service_uuid"]])
            save_lang.assert_called_with(False, ["eng"])
            save_play.assert_called_with(True, True, False)
            save_ts.assert_called_with(True, 10)
            self.assertTrue(dialog2.playback_page.hardware_decoding.isChecked())
            self.assertEqual(dialog2.timeshift_page.budget.value(), 10)
            dialog.close()
            dialog2.close()

    def setUp(self):
        self.discard = patch("satip_desktop.receiver_gui.QMessageBox.question",
                             return_value=QMessageBox.StandardButton.Discard)
        self.discard.start()

    def language_item(self, page, code):
        return next(page.list.item(i) for i in range(page.list.count())
                    if page.list.item(i).data(Qt.ItemDataRole.UserRole) == code)

    def test_post_scan_language_selection_filters_without_rescan_and_preserves_favourites(self):
        with tempfile.TemporaryDirectory() as directory:
            save = Mock(return_value=True)
            dialog = self.connected_dialog(directory, preferences=Preferences(), save_timeshift=Mock(),
                                           save_languages=save)
            german = {"service_uuid": "german", "name": "German", "languages": ["deu"]}
            english = {"service_uuid": "english", "name": "English", "languages": ["eng"]}
            bilingual = {"service_uuid": "both", "name": "Both", "languages": ["deu", "eng"]}
            unknown = {"service_uuid": "unknown", "name": "Unknown", "languages": ["und"]}
            dialog.show_channels([german], ["german"])
            dialog.worker = Mock()
            dialog.completed("scan", [german, english, bilingual, unknown], "")
            dialog.show_page("languages")
            page = dialog.languages_page
            self.assertEqual(page.list.count(), 3)
            self.assertIn("2 channels", self.language_item(page, "eng").text())
            dialog.receiver.scan = Mock()
            self.language_item(page, "eng").setCheckState(Qt.CheckState.Checked)
            self.language_item(page, "deu").setCheckState(Qt.CheckState.Unchecked)
            page.save()
            save.assert_called_once_with(False, ["eng"])
            self.assertEqual(dialog.current_page(), "languages")
            self.assertEqual({dialog.list.item(i).text() for i in range(dialog.list.count())}, {"English", "Both"})
            self.assertEqual(dialog.favourite_order(), ["german"])
            self.assertFalse(page.dirty())
            dialog.filter.setText("Eng")
            self.assertEqual(dialog.list.count(), 1)
            page.all_languages.setChecked(True)
            page.save()
            dialog.filter.clear()
            self.assertEqual(dialog.list.count(), 3)
            dialog.receiver.scan.assert_not_called()
            dialog.backend.start.assert_not_called()
            dialog.close()

    def test_language_preference_order_empty_selection_and_failed_save(self):
        with tempfile.TemporaryDirectory() as directory:
            save = Mock(return_value=False)
            dialog = self.connected_dialog(directory, save_languages=save)
            dialog.show_channels([{"service_uuid": "both", "name": "Both", "languages": ["deu", "eng"]}])
            page = dialog.languages_page
            self.language_item(page, "deu").setCheckState(Qt.CheckState.Unchecked)
            self.assertFalse(page.can_save())
            self.language_item(page, "eng").setCheckState(Qt.CheckState.Checked)
            self.language_item(page, "deu").setCheckState(Qt.CheckState.Checked)
            page.list.setCurrentItem(self.language_item(page, "eng"))
            page.up.click()
            self.assertEqual(page.selection(), (False, ["eng", "deu"]))
            page.save()
            save.assert_called_once_with(False, ["eng", "deu"])
            self.assertTrue(page.dirty())
            self.assertIn("Cannot save", page.status.text())
            self.assertEqual(dialog.language_preferences.audio_languages, ["deu"])
            with patch("satip_desktop.receiver_gui.QMessageBox.question",
                       return_value=QMessageBox.StandardButton.Cancel) as question:
                dialog.reject()
                question.assert_called_once()
            dialog.close()

    def test_cached_language_selection_and_unknown_language_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            entries = [{"service_uuid": "english", "name": "English", "languages": ["eng"]},
                       {"service_uuid": "unknown", "name": "Unknown", "languages": ["und"]}]
            (path / "scan-results.json").write_text(json.dumps({"channels": entries}))
            dialog = self.connected_dialog(directory, preferences=Preferences(audio_languages=["und"]),
                                           save_timeshift=Mock())
            self.assertEqual(dialog.list.count(), 1)
            self.assertEqual(dialog.list.item(0).text(), "Unknown")
            self.assertEqual(dialog.languages_page.selection(), (False, ["und"]))
            self.assertIn("Unknown / unspecified", self.language_item(dialog.languages_page, "und").text())
            self.assertFalse(dialog.languages_page.dirty())
            dialog.close()

    def tearDown(self):
        self.discard.stop()

    def button(self, listing, row, name):
        return listing.itemWidget(listing.item(row)).findChild(QToolButton, name)

    def preview_dialog(self, directory):
        dialog = ReceiverDialog(Mock(directory=Path(directory), running=True, source=""), directory)
        entries = [{"service_uuid": name, "name": name} for name in ("A", "B", "C")]
        dialog.show_channels(entries, ["A", "B", "C"])
        dialog.show_page("channels")
        dialog.opened = True
        dialog.show()
        APP.processEvents()
        return dialog

    def test_drag_preview_animates_insertion_gap_and_commits_only_on_drop(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.preview_dialog(directory)
            listing = dialog.favourites
            item = listing.item(0)
            listing.begin_preview(item)
            self.assertTrue(item.isHidden())
            self.assertEqual(listing.itemWidget(listing.gap).text(), "Drop here")
            listing.preview_at(QPoint(10, listing.viewport().height() - 2))
            self.assertGreater(listing.animations.animationCount(), 0)
            self.assertEqual(listing.animations.duration(), 140)
            listing.animations.setCurrentTime(140)
            self.assertEqual(dialog.favourite_order(), ["A", "B", "C"])
            self.assertTrue(dialog.unsaved.isHidden())
            self.assertFalse(dialog.can_save_favourites())
            mime = QMimeData()
            mime.setData(listing.MIME, b"favourite")
            event = Mock()
            event.source.return_value = listing
            event.mimeData.return_value = mime
            event.position.return_value = QPointF(10, listing.viewport().height() - 2)
            listing.dropEvent(event)
            APP.processEvents()
            self.assertEqual(dialog.favourite_order(), ["B", "C", "A"])
            self.assertFalse(item.isHidden())
            self.assertIsNone(listing.gap)
            self.assertFalse(dialog.unsaved.isHidden())
            event.setDropAction.assert_called_with(Qt.DropAction.MoveAction)
            dialog.close()

    def test_cancelled_drag_restores_order_and_uses_full_row_ghost(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.preview_dialog(directory)
            listing = dialog.favourites
            listing.setCurrentRow(0)
            def cancel(*_args):
                listing.preview_at(QPoint(10, listing.viewport().height() - 2))
                return Qt.DropAction.IgnoreAction
            with patch("satip_desktop.widgets.QDrag") as drag:
                drag.return_value.exec.side_effect = cancel
                listing.startDrag(Qt.DropAction.MoveAction)
                pixmap = drag.return_value.setPixmap.call_args.args[0]
                self.assertFalse(pixmap.isNull())
                self.assertGreater(pixmap.width(), 100)
            self.assertEqual(dialog.favourite_order(), ["A", "B", "C"])
            self.assertIsNone(listing.dragged)
            self.assertIsNone(listing.gap)
            self.assertTrue(dialog.unsaved.isHidden())
            self.assertFalse(listing.scroll_timer.isActive())
            dialog.close()

    def test_external_drag_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.preview_dialog(directory)
            event = Mock()
            event.source.return_value = object()
            dialog.favourites.dragEnterEvent(event)
            event.ignore.assert_called_once()
            dialog.close()

    def test_drag_edge_scroll_is_smooth_and_stops_on_cancel(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = self.preview_dialog(directory)
            entries = [{"service_uuid": str(i), "name": f"Channel {i}"} for i in range(50)]
            dialog.show_channels(entries, [str(i) for i in range(50)])
            APP.processEvents()
            listing = dialog.favourites
            listing.begin_preview(listing.item(0))
            listing.scroll_direction = 1
            listing.scroll_timer.start()
            point = listing.viewport().mapToGlobal(QPoint(10, listing.viewport().height() - 2))
            before = listing.verticalScrollBar().value()
            with patch("satip_desktop.widgets.QCursor.pos", return_value=point):
                listing.scroll_drag()
            self.assertGreater(listing.verticalScrollBar().value(), before)
            self.assertLessEqual(listing.verticalScrollBar().value() - before, 12)
            listing.finish_preview()
            self.assertFalse(listing.scroll_timer.isActive())
            self.assertEqual(dialog.favourite_order(), [str(i) for i in range(50)])
            dialog.close()

    def test_drag_handle_starts_native_move_for_its_own_row(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = ReceiverDialog(Mock(directory=Path(directory), running=True, source=""), directory)
            entries = [{"service_uuid": name, "name": name} for name in ("A", "B")]
            dialog.show_channels(entries, ["A", "B"])
            handle = dialog.favourites.itemWidget(dialog.favourites.item(1)).findChild(DragHandle)
            press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                                Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            move = QMouseEvent(QEvent.Type.MouseMove, QPointF(50, 50), QPointF(50, 50),
                               Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            handle.mousePressEvent(press)
            with patch.object(dialog.favourites, "startDrag") as drag:
                handle.mouseMoveEvent(move)
                drag.assert_called_once_with(Qt.DropAction.MoveAction)
            self.assertEqual(dialog.favourites.currentRow(), 1)
            dialog.close()

    def test_favourite_order_restore_edit_filter_and_save(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory), running=True, source="")
            dialog = ReceiverDialog(backend, directory)
            dialog.tuners.blockSignals(True)
            dialog.tuners.addItem("Tuner", "tuner")
            dialog.tuners.blockSignals(False)
            entries = [{"service_uuid": name, "name": name.title()} for name in ("one", "two", "three")]
            dialog.show_channels(entries, ["three", "one"])
            self.assertEqual(dialog.favourites.item(0).text(), "1. Three")
            self.assertEqual(dialog.favourites.item(1).text(), "2. One")
            self.assertEqual(dialog.list.count(), 1)
            self.assertEqual(dialog.list.item(0).text(), "Two")
            self.button(dialog.list, 0, "addChannel").click()
            dialog.add_favourite(entries[1])  # Duplicate additions do not change order.
            self.assertEqual(dialog.favourites.count(), 3)
            self.assertEqual(dialog.list.count(), 0)
            dialog.favourites.setCurrentRow(2)
            dialog.move_selected_favourite(-1)
            self.assertEqual(dialog.favourites.item(1).text(), "2. Two")
            dialog.filter.setText("One")
            self.assertEqual(dialog.favourites.count(), 3)
            self.button(dialog.favourites, 0, "removeChannel").click()
            self.assertEqual(dialog.favourites.item(0).text(), "1. Two")
            self.assertEqual(dialog.list.count(), 0)
            dialog.filter.setText("Three")
            self.assertEqual(dialog.list.item(0).text(), "Three")
            self.assertFalse(dialog.unsaved.isHidden())
            self.assertIsNone(self.button(dialog.favourites, 0, "moveUp"))
            self.assertIsNone(self.button(dialog.favourites, 1, "moveDown"))
            dialog.receiver.prepare = Mock()
            dialog.receiver.map_channels = Mock(return_value=[("two-channel", "Two"), ("one-channel", "One")])
            dialog.use_channels()
            dialog.worker.join(2)
            APP.processEvents()
            dialog.receiver.map_channels.assert_called_once_with([entries[1], entries[0]])
            self.assertEqual(dialog.selected, [("two-channel", "Two"), ("one-channel", "One")])
            dialog.show_page("channels")
            self.assertEqual(dialog.primary_button.text(), "Save and Close")
            button = self.button(dialog.favourites, 0, "removeChannel")
            self.assertEqual(button.text(), "")
            self.assertTrue(button.accessibleName())
            self.assertFalse(button.icon().isNull())
            self.assertEqual(dialog.scan_button.text(), "Search")
            dialog.close()

    def test_drag_reorder_is_saved_in_model_order(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = ReceiverDialog(Mock(directory=Path(directory), running=True, source=""), directory)
            entries = [{"service_uuid": name, "name": name} for name in ("A", "B", "C")]
            dialog.show_channels(entries, ["A", "B", "C"])
            from PySide6.QtCore import QModelIndex
            self.assertTrue(dialog.favourites.model().moveRows(QModelIndex(), 0, 1, QModelIndex(), 3))
            APP.processEvents()
            self.assertEqual([dialog.favourites.item(i).text() for i in range(3)], ["1. B", "2. C", "3. A"])
            dialog.close()

    def test_each_connect_explicitly_retriggers_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock()
            backend.directory = Path(directory)
            backend.running = True
            backend.source = ""
            backend.start.side_effect = lambda url, **kwargs: (setattr(backend, "source", url), backend.api())[1]
            dialog = ReceiverDialog(backend, directory)
            with patch.object(dialog.receiver, "tuners", return_value=[("tuner", "DVB-S")]):
                for _ in range(2):
                    dialog.connect_backend()
                    dialog.worker.join(timeout=2)
                    self.assertFalse(dialog.worker.is_alive())
                    APP.processEvents()
                    self.assertIsNone(dialog.worker)
            self.assertEqual(backend.start.call_count, 2)
            self.assertEqual(backend.api.return_value.request.call_count, 2)
            backend.api.return_value.request.assert_called_with(
                "hardware/satip/discover", write=True, op="all")
            self.assertEqual(dialog.tuners.count(), 1)
            self.assertTrue(dialog.scan_button.isEnabled())
            dialog.close()

    def test_http_fallback_automatically_loads_single_server(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory), running=True, source="")
            backend.start.side_effect = lambda url, **kwargs: (setattr(backend, "source", url), backend.api())[1]
            dialog = ReceiverDialog(backend, directory)
            server = {"name": "Digibit", "address": "192.168.1.2",
                      "url": "http://192.168.1.2:38400/description.xml"}
            with patch.object(dialog.receiver, "wait_tuners", side_effect=[[], [("tuner", "DVB-S")]]), \
                    patch("satip_desktop.receiver.search_servers", return_value=[server]) as search:
                dialog.connect_backend()
                dialog.worker.join(timeout=2)
                APP.processEvents()
            search.assert_called_once()
            backend.start.assert_called_with(server["url"], discover=True)
            self.assertEqual(dialog.url.text(), server["url"])
            self.assertEqual(dialog.tuners.count(), 1)
            self.assertTrue(dialog.scan_button.isEnabled())
            dialog.close()

    def test_multiple_http_servers_require_selection_before_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory), running=True, source="")
            backend.start.side_effect = lambda url, **kwargs: (setattr(backend, "source", url), backend.api())[1]
            dialog = ReceiverDialog(backend, directory)
            servers = [{"name": "Tuner", "address": f"192.168.1.{i}",
                        "url": f"http://192.168.1.{i}:38400/description.xml"} for i in (2, 3)]
            with patch.object(dialog.receiver, "wait_tuners", return_value=[]), \
                    patch("satip_desktop.receiver.search_servers", return_value=servers):
                dialog.connect_backend()
                dialog.worker.join(timeout=2)
                APP.processEvents()
            backend.start.assert_called_once_with("", discover=True)
            self.assertEqual(dialog.servers.count(), 2)
            self.assertTrue(dialog.server_button.isEnabled())
            self.assertFalse(dialog.scan_button.isEnabled())
            dialog.servers.setCurrentIndex(1)
            with patch.object(dialog.receiver, "wait_tuners", return_value=[("tuner", "DVB-S")]), \
                    patch("satip_desktop.receiver.search_servers") as search:
                dialog.server_button.click()
                dialog.worker.join(timeout=2)
                APP.processEvents()
            search.assert_not_called()
            backend.start.assert_called_with(servers[1]["url"], discover=True)
            self.assertEqual(dialog.tuners.count(), 1)
            dialog.close()

    def test_explicit_url_failure_does_not_scan_subnet(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory), running=True, source="")
            backend.start.side_effect = lambda url, **kwargs: (setattr(backend, "source", url), backend.api())[1]
            dialog = ReceiverDialog(backend, directory)
            dialog.url.setText("http://192.168.1.2:38400/description.xml")
            with patch.object(dialog.receiver, "wait_tuners", return_value=[]), \
                    patch("satip_desktop.receiver.search_servers") as search:
                dialog.connect_backend()
                dialog.worker.join(timeout=2)
                APP.processEvents()
            search.assert_not_called()
            self.assertFalse(dialog.scan_button.isEnabled())
            dialog.close()


    def test_open_restores_tuner_input_and_saved_channel_choices(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            saved = {"url": "http://receiver/desc.xml", "frontend": "second", "name": "Tuner 2", "position": 3}
            (path / "source.json").write_text(json.dumps(saved))
            entries = [{"service_uuid": "one", "name": "One"}, {"service_uuid": "two", "name": "Two"}]
            (path / "scan-results.json").write_text(json.dumps({"channels": entries}))
            (path / "channels.json").write_text(json.dumps({"channels": [], "services": ["two"]}))
            backend = Mock(directory=path, running=True, source=saved["url"])
            dialog = ReceiverDialog(backend, directory)
            with patch.object(dialog.receiver, "connect", return_value={"tuners": [("first", "Tuner 1"), ("second", "Tuner 2")],
                                                                         "servers": [], "url": saved["url"]}) as connect:
                dialog.show()
                APP.processEvents()
                dialog.worker.join(timeout=2)
                APP.processEvents()
            connect.assert_called_once()
            self.assertEqual(dialog.tuners.currentData(), "second")
            self.assertEqual(dialog.position.value(), 3)
            self.assertEqual(dialog.list.count(), 1)
            self.assertEqual(dialog.list.item(0).text(), "One")
            self.assertEqual(dialog.favourites.item(0).text(), "1. Two")
            self.assertTrue(dialog.can_save_favourites())
            dialog.close()

    def test_unavailable_saved_tuner_stays_visible_and_retryable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            saved = {"url": "http://receiver/desc.xml", "frontend": "saved", "name": "My tuner", "position": 2}
            (path / "source.json").write_text(json.dumps(saved))
            backend = Mock(directory=path, running=True, source=saved["url"])
            dialog = ReceiverDialog(backend, directory)
            with patch.object(dialog.receiver, "connect", return_value={"tuners": [], "servers": [], "url": saved["url"]}):
                dialog.connect_backend(restoring=True)
                dialog.worker.join(timeout=2)
                APP.processEvents()
            self.assertIn("My tuner", dialog.tuners.currentText())
            self.assertIsNone(dialog.tuners.currentData())
            self.assertFalse(dialog.scan_button.isEnabled())
            self.assertTrue(dialog.retry_button.isEnabled())
            self.assertEqual(json.loads((path / "source.json").read_text()), saved)
            dialog.close()

    def test_available_rows_have_add_buttons_not_checkboxes_and_filter_excludes_favourites(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = ReceiverDialog(Mock(directory=Path(directory), running=True, source=""), directory)
            entries = [{"service_uuid": "one", "name": "One"}, {"service_uuid": "two", "name": "Two"}]
            dialog.show_channels(entries)
            self.assertFalse(dialog.can_save_favourites())
            self.assertFalse(hasattr(dialog, "all_button"))
            self.assertFalse(hasattr(dialog, "add_button"))
            self.assertTrue(all(not (dialog.list.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable)
                                for i in range(dialog.list.count())))
            dialog.filter.setText("Two")
            self.assertEqual(dialog.list.count(), 1)
            self.button(dialog.list, 0, "addChannel").click()
            self.assertEqual(dialog.favourite_order(), ["two"])
            self.assertEqual(dialog.list.count(), 0)
            dialog.filter.setText("")
            self.assertEqual(dialog.list.item(0).text(), "One")
            self.button(dialog.favourites, 0, "removeChannel").click()
            self.assertEqual(dialog.list.count(), 2)
            dialog.close()

    def test_scan_keeps_saved_favourites_while_new_results_remain_available(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = ReceiverDialog(Mock(directory=Path(directory), running=True, source=""), directory)
            saved = {"service_uuid": "saved", "name": "Saved"}
            fresh = {"service_uuid": "new", "name": "New"}
            dialog.show_channels([saved], ["saved"])
            dialog.worker = Mock()
            dialog.completed("scan", [fresh], "")
            self.assertEqual(dialog.favourite_order(), ["saved"])
            self.assertEqual(dialog.list.count(), 1)
            self.assertEqual(dialog.list.item(0).text(), "New")
            self.assertTrue(dialog.unsaved.isHidden())
            dialog.close()

    def test_close_warns_about_unsaved_changes_and_cancel_keeps_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = ReceiverDialog(Mock(directory=Path(directory), running=True, source=""), directory)
            entry = {"service_uuid": "one", "name": "One"}
            dialog.show_channels([entry])
            dialog.add_favourite(entry)
            with patch("satip_desktop.receiver_gui.QMessageBox.question",
                       return_value=QMessageBox.StandardButton.Cancel) as question:
                dialog.reject()
                question.assert_called_once()
            self.assertEqual(dialog.favourite_order(), ["one"])
            dialog.close()

    def test_live_results_and_cancelled_progress_do_not_claim_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = ReceiverDialog(Mock(directory=Path(directory), running=True, source=""), directory)
            progress = {"phase": "search", "completed": 2, "total": 10, "failed": 0,
                        "channels": [{"name": "One"}], "message": "Searching…"}
            dialog.update_progress(progress)
            self.assertEqual(dialog.found_list.item(0).text(), "One")
            self.assertEqual(dialog.scan_count.text(), "1 channel found")
            self.assertEqual(dialog.scan_progress.value(), 2)
            self.assertEqual(dialog.scan_progress.maximum(), 10)
            dialog.cancel()
            dialog.update_progress(progress)
            self.assertIn("Stopping", dialog.status.text())
            dialog.update_progress({**progress, "phase": "cancelled", "message": "Search stopped"})
            self.assertEqual(dialog.status.text(), "Search stopped")
            self.assertEqual(dialog.scan_progress.value(), 2)
            dialog.close()
