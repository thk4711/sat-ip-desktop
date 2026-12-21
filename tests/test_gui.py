from concurrent.futures import Future
import json
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt, QEvent, QPointF, QPoint
from PySide6.QtGui import QFontMetrics, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget, QStyleOptionViewItem, QDialog, QMessageBox

from satip_desktop.config import Connection, Preferences, load_preferences
from satip_desktop.dialogs import AboutDialog, Fader, application_version
from satip_desktop.gui import Window
from satip_desktop.player import Player
from satip_desktop.video import framebuffer_size
from satip_desktop.widgets import NUMBER_ROLE, PROGRAMME_ROLE

from test_playback import tracks


APP = QApplication.instance() or QApplication([])


class Core:
    def __init__(self):
        self.commands = []
        self.terminated = False
        self.track_list = tracks()
        self.demuxer_cache_duration = 1.5

    def command_async(self, *args):
        self.commands.append(args)
        future = Future()
        if args[0] not in ("set", "loadfile", "stop"):
            future.set_exception(ValueError("Not a libmpv command"))
        else:
            future.set_result(None)
        return future

    def terminate(self):
        self.terminated = True


class FakeVideo(QWidget):
    def __init__(self, player, parent=None):
        super().__init__(parent)
        self.stopped = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def shutdown(self):
        self.stopped = True


class QtTests(unittest.TestCase):
    def test_autoplay_waits_for_video_and_uses_saved_favourite_exactly_once(self):
        self.window.render_ready = False
        self.window.local_backend.playback.return_value = (self.preferences.connection, "private")
        self.window.backend_worker = Mock()
        self.window.local_started([("b" * 32, "Other TV"), ("a" * 32, "Saved TV")], "")
        self.assertEqual(self.player.state, "idle")
        self.assertEqual(self.window.channel_selector.currentData(), "a" * 32)
        self.assertFalse(any(command[0] == "loadfile" for command in self.core.commands))
        self.window.ready()
        for _ in range(4):
            APP.processEvents()
        self.assertEqual(self.player.state, "loading")
        self.window.ready()
        APP.processEvents()
        self.assertEqual(sum(command[0] == "loadfile" for command in self.core.commands), 1)

    def _finish_mock_settings(self, dialog_mock, result=QDialog.DialogCode.Rejected):
        callback = dialog_mock.finished.connect.call_args.args[0]
        callback(result)

    def test_settings_open_while_paused_without_stopping_or_reloading(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.player.timeshift_status = {"enabled": True, "available": True, "paused": True}
        before = len(self.core.commands)
        with patch("satip_desktop.receiver_gui.ReceiverDialog") as dialog, \
                patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            self.window.configure_receiver()
            self.assertTrue(dialog.call_args.kwargs["source_ready"])
            dialog.return_value.setModal.assert_called_once_with(False)
            dialog.return_value.show.assert_called_once()
            self.window.configure_receiver(timeshift=True)
            dialog.return_value.show_page.assert_called_once_with("timeshift")
            self.assertEqual(dialog.call_count, 1)
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Rejected)
        self.assertIsNone(self.window.settings_dialog)
        self.assertTrue(self.window.receiver_button.isEnabled())
        self.assertFalse(hasattr(self.window, "timeshift_button"))
        self.assertTrue(self.player.timeshift_status["paused"])
        self.assertFalse(any(command[0] in ("loadfile", "stop") for command in self.core.commands[before:]))

    def test_time_shift_tab_save_preserves_paused_playback_and_persists(self):
        self.local_settings_save(disable=True)
        self.assertFalse(load_preferences(self.path).timeshift_enabled)
        self.assertEqual(load_preferences(self.path).timeshift_gib, 12)

    def local_settings_save(self, disable=False):
        self.window.local_backend.directory = Path(self.directory.name)
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.player.timeshift_status = {"enabled": True, "available": True, "paused": True}
        before = len(self.core.commands)
        with patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            self.window.configure_receiver(timeshift=True)
            dialog = self.window.settings_dialog
            self.assertIsNotNone(dialog)
            self.assertFalse(dialog.isModal())
            self.assertTrue(dialog.isVisible())
            self.assertEqual(list(dialog.page_info), ["tuner", "channels", "languages", "playback", "timeshift", "logos"])
            self.assertEqual(dialog.current_page(), "timeshift")
            page = dialog.timeshift_page
            page.budget.setValue(12)
            page.enabled.setChecked(not disable)
            dialog.primary_button.click()
            self.assertFalse(page.dirty())
            dialog.reject()
            APP.processEvents()
        self.assertIsNone(self.window.settings_dialog)
        self.assertEqual(self.player.timeshift_gib, 12)
        self.assertTrue(self.player.timeshift_status["paused"])
        self.assertFalse(any(command[0] in ("loadfile", "stop") for command in self.core.commands[before:]))

    def test_failed_time_shift_save_does_not_apply_preferences(self):
        with patch("satip_desktop.gui.save_preferences", side_effect=OSError):
            self.assertFalse(self.window.save_timeshift(False, 12))
        self.assertEqual(self.window.preferences, self.preferences)
        self.assertEqual(self.player.timeshift_gib, self.preferences.timeshift_gib)
        self.assertEqual(self.player.timeshift_enabled, self.preferences.timeshift_enabled)

    def test_language_save_preserves_paused_playback_and_persists_order(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.player.timeshift_status = {"enabled": True, "available": True, "paused": True}
        before = list(self.core.commands)
        self.assertTrue(self.window.save_languages(False, ["eng", "deu"]))
        self.assertEqual(load_preferences(self.path).audio_languages, ["eng", "deu"])
        self.assertEqual(self.player.audio_languages, ["eng", "deu"])
        self.assertTrue(self.player.timeshift_status["paused"])
        self.assertEqual(self.core.commands, before)
        self.assertTrue(self.window.save_languages(True, []))
        self.assertTrue(load_preferences(self.path).all_languages)
        self.assertEqual(self.player.audio_languages, [])

    def test_failed_language_save_does_not_apply_preferences(self):
        with patch("satip_desktop.gui.save_preferences", side_effect=OSError):
            self.assertFalse(self.window.save_languages(False, ["eng"]))
        self.assertEqual(self.window.preferences, self.preferences)
        self.assertEqual(self.player.audio_languages, self.preferences.audio_languages)

    def test_channel_session_snapshots_audio_preferences(self):
        items = tracks()
        items.append({**items[1], "id": 3, "src-id": 302, "lang": "eng"})
        self.player.audio_languages = ["eng", "deu"]
        self.player.play(self.preferences.connection, "")
        self.player.audio_languages = ["deu"]  # Save while TV is loading/playing.
        self.player._handle_tracks(self.player.generation, items)
        self.assertIn(("set", "aid", 3), self.core.commands)

    def test_demo_settings_use_time_shift_tab_without_backend_or_profile_writes(self):
        self.window.demo_mode = True
        self.window.local_backend = None
        with patch("satip_desktop.gui.save_preferences") as save:
            self.window.configure_receiver()
            dialog = self.window.settings_dialog
            self.assertIsNotNone(dialog)
            self.assertFalse(dialog.isModal())
            self.assertEqual(list(dialog.page_info), ["playback", "timeshift", "logos"])
            self.assertEqual(dialog.current_page(), "timeshift")
            dialog.timeshift_page.budget.setValue(8)
            dialog.primary_button.click()
            dialog.reject()
            APP.processEvents()
            save.assert_not_called()
        self.assertIsNone(self.window.settings_dialog)
        self.assertEqual(self.player.timeshift_gib, 8)

    def test_settings_choose_setup_only_without_a_saved_lineup(self):
        with patch("satip_desktop.receiver_gui.ReceiverDialog") as dialog, \
                patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            self.window.configure_receiver()
            self.assertTrue(dialog.call_args.kwargs["first_run"])
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Rejected)
            (self.window.local_backend.directory / "channels.json").write_text('{"channels": []}')
            self.window.configure_receiver()
            self.assertFalse(dialog.call_args.kwargs["first_run"])
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Rejected)
            self.window.configure_receiver(timeshift=True)
            self.assertFalse(dialog.call_args.kwargs["first_run"])
            dialog.return_value.show_page.assert_called_once_with("timeshift")
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Rejected)

    def test_saving_favourite_order_keeps_current_playback_and_buffer(self):
        self.player.connection = self.preferences.connection
        self.window.set_catalogue([("a" * 32, "Saved TV"), ("b" * 32, "Other TV")])
        self.player.set_state("playing")
        before = len(self.core.commands)
        with patch("satip_desktop.receiver_gui.ReceiverDialog") as dialog, \
                patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            dialog.return_value.selected = [("b" * 32, "Other TV"), ("a" * 32, "Saved TV")]
            self.window.configure_receiver()
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Accepted)
        self.assertEqual(self.window.channel_selector.currentData(), "a" * 32)
        self.assertEqual(self.player.state, "playing")
        self.assertFalse(any(command[0] in ("loadfile", "stop") for command in self.core.commands[before:]))

    def test_disruptive_settings_ask_and_wait_for_stop_before_backend_work(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        completed = Mock()
        before = len(self.core.commands)
        with patch("satip_desktop.gui.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.window.interrupt_for_settings("Searching for channels", completed)
        completed.assert_called_once_with(False)
        self.assertFalse(any(command[0] == "stop" for command in self.core.commands[before:]))
        completed.reset_mock()
        with patch("satip_desktop.gui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.window.interrupt_for_settings("Searching for channels", completed)
        completed.assert_not_called()
        APP.processEvents()
        completed.assert_called_once_with(True)
        self.assertTrue(self.window.settings_interrupted)

    def test_unavailable_pause_explanation_survives_playing_status_updates(self):
        self.player.set_state("playing")
        message = "Time shifting unavailable: history folder permissions must be 0700."
        self.player._handle_timeshift_notice(self.player.generation, message)
        self.window.state_changed("playing")
        self.assertFalse(self.window.pause_button.isEnabled())
        self.assertFalse(self.window.timeshift_label.isHidden())
        self.assertTrue(self.window.timeshift_label.isVisible())
        self.assertTrue(self.window.timeline_row.isVisible())
        self.assertFalse(self.window.timeline.isVisible())
        self.assertFalse(self.window.live_button.isVisible())
        self.assertEqual(self.window.timeshift_label.text(), message)
        self.assertEqual(self.window.pause_button.toolTip(), message)
        self.player._handle_timeshift(self.player.generation, {"available": True, "enabled": False, "paused": False})
        self.assertTrue(self.window.pause_button.isEnabled())
        self.assertTrue(self.window.timeshift_label.isHidden())

    def test_retry_is_contextual_and_not_a_normal_playback_control(self):
        self.player.set_state("error")
        self.assertFalse(self.window.retry_button.isHidden())
        self.assertTrue(self.window.retry_button.isEnabled())
        self.window.retry_button.click()
        self.assertEqual(self.player.state, "loading")
        self.assertTrue(self.window.retry_button.isHidden())

    def test_closing_interrupted_settings_resumes_saved_channel_only_after_safe_stop(self):
        self.player.connection = self.preferences.connection
        self.window.local_backend.playback.return_value = (self.preferences.connection, "private")
        self.window.set_catalogue([("a" * 32, "TV")])
        self.player.set_state("playing")
        with patch("satip_desktop.receiver_gui.ReceiverDialog") as dialog, \
                patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            dialog.return_value.source_ready = True
            self.window.configure_receiver()
            with patch("satip_desktop.gui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
                self.window.interrupt_for_settings("Searching for channels", Mock())
            APP.processEvents()
            self.assertEqual(self.player.state, "idle")
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Rejected)
        self.assertEqual(self.player.state, "loading")
        self.assertTrue(any(command[0] == "loadfile" for command in self.core.commands))

    def test_failed_tuner_setup_does_not_claim_safe_automatic_resume(self):
        self.window.set_catalogue([("a" * 32, "TV")])
        with patch("satip_desktop.receiver_gui.ReceiverDialog") as dialog, \
                patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            dialog.return_value.source_ready = False
            self.window.configure_receiver()
            self.window.settings_interrupted = True
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Rejected)
        self.assertFalse(self.window.receiver_ready)
        self.assertIn("retry", self.window.status.text())
        self.assertFalse(any(command[0] == "loadfile" for command in self.core.commands))

    def test_preferences_window_is_modeless_refocuses_and_closes_with_main_window(self):
        self.window.local_backend.directory = Path(self.directory.name)
        (self.window.local_backend.directory / "channels.json").write_text('{"channels": []}')
        self.window.local_backend.playback.return_value = (self.preferences.connection, "private")
        self.window.set_catalogue([("a" * 32, "TV")])
        self.window.render_ready = True
        with patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            self.window.configure_receiver()
            dialog = self.window.settings_dialog
            self.assertIsNotNone(dialog)
            self.assertFalse(dialog.isModal())
            self.assertTrue(dialog.isVisible())
            self.assertFalse(self.window._settings_blocking_playback())
            # Re-opening Preferences reuses and switches the existing modeless window.
            self.window.configure_receiver(timeshift=True)
            self.assertIs(self.window.settings_dialog, dialog)
            self.assertEqual(dialog.current_page(), "timeshift")
            # Disruptive operation blocks playback while Preferences owns the backend.
            dialog.pending_operation = True
            self.assertTrue(self.window._settings_blocking_playback())
            dialog.pending_operation = False
            # Closing the main window closes the open Preferences window cleanly.
            self.window.close()
            self.assertIsNone(self.window.settings_dialog)
            self.assertFalse(dialog.isVisible())

    def test_video_double_click_toggles_fullscreen_without_reloading_or_stopping(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        before = len(self.core.commands)
        QTest.mouseDClick(self.window.video, Qt.MouseButton.LeftButton)
        APP.processEvents()
        self.assertTrue(self.window.isFullScreen())
        self.assertTrue(self.window.controls.isHidden())
        QTest.mouseRelease(self.window.video, Qt.MouseButton.LeftButton)
        QTest.mouseDClick(self.window.video, Qt.MouseButton.LeftButton)
        APP.processEvents()
        self.assertFalse(self.window.isFullScreen())
        self.assertIs(self.window.focusWidget(), self.window.video)
        QTest.mouseDClick(self.window.video, Qt.MouseButton.RightButton)
        self.assertFalse(self.window.isFullScreen())
        self.assertFalse(any(command[0] in ("loadfile", "stop") for command in self.core.commands[before:]))
        QTest.mouseClick(self.window.video, Qt.MouseButton.LeftButton)
        self.assertFalse(any(command[0] == "osd-overlay" for command in self.core.commands[before:]))

    def test_time_shift_buttons_shortcuts_and_live_epg_label(self):
        engine = Mock()
        self.player.timeshift_engine = engine
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        status = {"available": True, "enabled": True, "paused": True,
                  "behind_live_seconds": 65, "available_seconds": 120, "reveal": True}
        self.player._handle_timeshift(self.player.generation, status)
        self.assertTrue(self.window.pause_button.isEnabled())
        self.assertEqual(self.window.pause_button.accessibleName(), "Resume")
        self.assertIn("1:05 behind live", self.window.timeshift_label.text())
        self.assertIn("Live programme information", self.window.programme.accessibleDescription())
        self.window.pause_button.click()
        self.window.back_button.click()
        self.window.forward_button.click()
        self.window.live_button.click()
        self.window.video.setFocus()
        QTest.keyClick(self.window.video, Qt.Key.Key_Space)
        QTest.keyClick(self.window.video, Qt.Key.Key_PageUp)
        QTest.keyClick(self.window.video, Qt.Key.Key_PageDown)
        QTest.keyClick(self.window.video, Qt.Key.Key_Home)
        self.assertEqual([call.args for call in engine.request.call_args_list],
                         [("pause", 0), ("seek", -30), ("seek", 30), ("live", 0)] * 2)
        self.window.volume.setFocus()
        QTest.keyClick(self.window.volume, Qt.Key.Key_Home)
        self.assertEqual(engine.request.call_count, 8)
        self.assertFalse(any(command[0] == "osd-overlay" for command in self.core.commands))
        self.player.timeshift_engine = None

    def test_stale_time_shift_status_and_reader_end_do_not_cancel_playback(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        before = dict(self.player.timeshift_status)
        self.player._handle_timeshift(self.player.generation - 1, {"paused": True})
        self.assertEqual(self.player.timeshift_status, before)
        engine = Mock()
        self.player.timeshift_engine = engine
        self.player._handle_event("ended", 2)
        self.assertEqual(self.player.state, "playing")
        self.player.set_state("loading")
        self.player._handle_event("ended", 2)
        self.assertEqual(self.player.state, "loading")
        self.player._handle_event("ended", 4)
        engine.request.assert_called_with("recover")
        self.assertEqual(self.player.state, "loading")
        self.player.timeshift_engine = None
        self.player.retiring_timeshift = engine
        self.player.set_state("stopping")
        self.player._handle_event("ended", 2)
        self.assertEqual(self.player.state, "stopping")
        self.player.retiring_timeshift = None

    def test_channel_list_rows_show_number_name_and_programme_at_readable_size(self):
        selector = self.window.channel_selector
        self.window.set_catalogue([("a" * 32, "Das Erste HD"), ("b" * 32, "ZDF HD")])
        now = time.time()
        self.window.guide.cache["a" * 32] = [{"title": "Tagesschau", "start": now - 10, "stop": now + 100}]
        self.window.refresh_channel_titles()
        option = QStyleOptionViewItem()
        option.font = selector.font()
        index = selector.model().index(0, 0)
        self.assertGreaterEqual(selector.itemDelegate().sizeHint(option, index).height(),
                                QFontMetrics(selector.font()).height() * 2)
        self.assertEqual(selector.itemData(0, NUMBER_ROLE), 1)
        self.assertEqual(selector.itemData(1, NUMBER_ROLE), 2)
        self.assertEqual(selector.itemData(0, PROGRAMME_ROLE), "Tagesschau")
        self.assertEqual(selector.itemData(1, PROGRAMME_ROLE), "")

    def test_sidebar_search_filters_and_activates_without_retuning_on_typing(self):
        self.window.local_backend.playback.side_effect = lambda uuid, name: (
            Connection(channel_uuid=uuid, channel_name=name), "private")
        self.window.set_catalogue([("a" * 32, "Das Erste HD"), ("b" * 32, "ZDF HD"), ("c" * 32, "arte HD")])
        self.assertTrue(self.window.side_panel.isHidden())
        self.window.sidebar_button.click()
        self.assertFalse(self.window.side_panel.isHidden())
        before = list(self.core.commands)
        self.window.search.setText("zdf")
        selector = self.window.channel_selector
        self.assertEqual([selector.item(i).isHidden() for i in range(3)], [True, False, True])
        self.assertEqual(self.core.commands, before)
        self.window.search.setText("3")
        self.assertEqual(selector.first_visible(), 2)
        self.window.activate_search()
        self.assertEqual(selector.currentData(), "c" * 32)
        self.assertEqual(self.window.search.text(), "")
        self.assertFalse(any(selector.item(i).isHidden() for i in range(3)))
        self.window.sidebar_button.click()
        self.assertTrue(self.window.side_panel.isHidden())

    def test_channel_list_shows_current_titles_without_retuning_and_expires_them(self):
        uuid, other = "a" * 32, "b" * 32
        self.window.set_catalogue([(uuid, "Das Erste HD"), (other, "ZDF HD")])
        now = time.time()
        self.window.guide.cache[uuid] = [{"title": "<b>Tagesschau</b>", "start": now - 10, "stop": now + 100}]
        self.window.guide.cache[other] = [{"title": "Expired", "start": now - 100, "stop": now - 1}]
        selector = self.window.channel_selector
        index = selector.currentIndex()
        before = list(self.core.commands)
        self.window.guide.publish()
        self.assertEqual(selector.itemText(0), "Das Erste HD")
        self.assertEqual(selector.itemData(0, PROGRAMME_ROLE), "<b>Tagesschau</b>")
        self.assertEqual(selector.itemData(1, PROGRAMME_ROLE), "")
        self.assertIn("&lt;b&gt;", selector.itemData(0, Qt.ItemDataRole.ToolTipRole))
        self.assertEqual(selector.currentIndex(), index)
        self.assertEqual(selector.itemData(0), uuid)
        self.assertEqual(self.core.commands, before)
        with patch("satip_desktop.gui.time.time", return_value=now + 200):
            self.window.refresh_channel_titles()
        self.assertEqual(selector.itemData(0, PROGRAMME_ROLE), "")

    def test_video_click_does_not_show_banner_or_retune_in_either_window_mode(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        for fullscreen in (False, True):
            with self.subTest(fullscreen=fullscreen):
                if fullscreen:
                    self.window.toggle_fullscreen()
                before = list(self.core.commands)
                for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
                    QTest.mouseClick(self.window.video, button)
                self.assertEqual(self.core.commands, before)
                self.assertIs(self.window.focusWidget(), self.window.video)
                self.assertEqual(self.window.controls.isHidden(), fullscreen)

    def test_channel_start_and_programme_updates_do_not_show_banner(self):
        uuid = self.preferences.connection.channel_uuid
        now = time.time()
        self.window.set_catalogue([(uuid, "Das Erste HD")])
        self.window.guide.cache[uuid] = [
            {"title": "Current show", "start": now - 100, "stop": now + 100},
            {"title": "Next show", "start": now + 100, "stop": now + 200}]
        self.player.connection = self.preferences.connection
        for fullscreen in (False, True):
            with self.subTest(fullscreen=fullscreen):
                if fullscreen:
                    self.window.toggle_fullscreen()
                self.player.set_state("loading")
                before = len(self.core.commands)
                self.player._handle_result(self.player.generation, "playing")
                self.window.guide.publish()
                self.assertEqual(self.player.state, "playing")
                self.assertFalse(any(command[0] == "osd-overlay" for command in self.core.commands[before:]))
                self.assertIn("Current show", self.window.programme.text())
                self.assertIn("Next show", self.window.programme.toolTip())
        self.player.volume(40, False)
        before = len(self.core.commands)
        self.window.guide.publish()
        self.assertEqual(len(self.core.commands), before)

    def setUp(self):
        # D-Bus services remain disabled by the offscreen test platform.
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "preferences.json"
        self.player = Player()
        self.core = self.player.core = Core()
        self.preferences = Preferences(connection=Connection(channel_uuid="a" * 32))
        self.window = Window(self.preferences, self.path, player=self.player, video_factory=FakeVideo)
        self.window.local_backend = Mock(directory=Path(self.directory.name))
        self.window.local_backend.api.return_value.request.return_value = {"entries": []}
        self.window.receiver_ready = True
        self.window.show()
        self.window.activateWindow()
        self.player.ready.emit()
        APP.processEvents()

    def test_channel_search_survives_catalogue_and_programme_refresh(self):
        entries = [("a" * 32, "Alpha"), ("b" * 32, "Beta")]
        self.window.set_catalogue(entries)
        self.window.search.setText("Alpha")
        self.window.set_catalogue(entries)
        self.assertTrue(self.window.channel_selector.item(1).isHidden())
        now = time.time()
        self.window.guide.cache["b" * 32] = [{"start": now - 10, "stop": now + 100,
                                             "title": "Alpha programme"}]
        self.window.refresh_channel_titles()
        self.assertFalse(self.window.channel_selector.item(1).isHidden())

    def test_escape_closes_fullscreen_panel_with_search_or_list_focus(self):
        self.window.FADE_DURATION = 0
        self.window.set_catalogue([("a" * 32, "Alpha")])
        self.window.toggle_fullscreen()
        for control in (self.window.search, self.window.channel_selector):
            self.window.set_sidebar_visible(True)
            control.setFocus()
            APP.processEvents()
            QTest.keyClick(control, Qt.Key.Key_Escape)
            self.assertFalse(self.window.panel_open())
            self.assertTrue(self.window.isFullScreen())
            self.assertIs(self.window.focusWidget(), self.window.video)

    def test_failed_profile_load_blocks_settings_and_exit_writes(self):
        self.path.write_text("malformed original profile")
        self.window.preferences_writable = False
        self.assertFalse(self.window.save_timeshift(False, 8))
        self.assertFalse(self.window.save_languages(True, []))
        self.window.close()
        self.assertEqual(self.path.read_text(), "malformed original profile")

    def test_preparing_time_shift_message_is_effectively_visible(self):
        self.player.set_state("playing")
        self.window.timeshift_changed({"preparing": True})
        self.assertTrue(self.window.timeshift_label.isVisible())
        self.assertFalse(self.window.timeline.isVisible())
        self.assertFalse(self.window.live_button.isVisible())

    def test_window_state_and_sidebar_roundtrip(self):
        self.window.set_catalogue([("a" * 32, "Alpha")])
        self.window.set_sidebar_visible(True)
        self.window.showMaximized()
        APP.processEvents()
        self.window.close()
        saved = load_preferences(self.path)
        self.assertTrue(saved.maximized)
        self.assertTrue(saved.sidebar_visible)
        self.assertGreaterEqual(saved.width, 480)
        self.assertGreaterEqual(saved.height, 320)

    def test_about_has_version_credits_and_legal_information(self):
        dialog = AboutDialog(self.window)
        self.assertEqual(dialog.version.text(), application_version())
        self.assertEqual([dialog.tabs.tabText(i) for i in range(dialog.tabs.count())],
                         ["Credits", "Legal"])
        dialog.close()

    def test_fader_finishes_and_recovers_from_interrupted_hide(self):
        widget = QWidget(self.window)
        widget.hide()
        fader = Fader(widget, 0)
        fader.fade_in()
        self.assertTrue(widget.isVisible())
        fader.fade_out()
        self.assertTrue(widget.isHidden())
        fader.fade_in()
        fader.stop()
        self.assertFalse(fader.effect.isEnabled())
        self.assertEqual(fader.effect.opacity(), 1.0)

    def tearDown(self):
        self.window.close()
        self.player.shutdown_thread.join(timeout=2)
        if self.window.guide.worker:
            self.window.guide.worker.join(timeout=2)
        for _ in range(4):
            APP.processEvents()
        self.directory.cleanup()

    def test_control_bar_is_compact_accessible_and_has_no_remote_server_setup(self):
        self.assertFalse(hasattr(self.window, "settings_button"))
        self.assertFalse(hasattr(self.window, "configure"))
        self.assertFalse(hasattr(self.window, "play_button"))
        self.assertFalse(hasattr(self.window, "stop_button"))
        self.assertTrue(self.window.retry_button.isHidden())
        self.assertEqual(self.window.live_button.text(), "LIVE")
        self.assertIn("clear buffered history", self.window.live_button.toolTip())
        for button in (self.window.pause_button, self.window.back_button, self.window.forward_button,
                       self.window.mute, self.window.fullscreen_button,
                       self.window.menu_button, self.window.sidebar_button, self.window.guide_button):
            self.assertEqual(button.text(), "")
            self.assertTrue(button.accessibleName())
            self.assertTrue(button.toolTip())
            self.assertFalse(button.icon().isNull())
        self.assertIn(self.window.receiver_button, self.window.menu.actions())
        self.assertEqual(self.window.receiver_button.shortcut().toString(), "Ctrl+,")
        self.window.mute.setChecked(True)
        self.assertEqual(self.window.mute.accessibleName(), "Unmute")
        self.window.resize(1000, 700)
        APP.processEvents()
        self.assertFalse(self.window.volume.isHidden())
        self.window.resize(600, 500)
        APP.processEvents()
        self.assertTrue(self.window.volume.isHidden())

    def test_status_page_covers_video_until_playing_and_offers_one_action(self):
        self.window.state_changed("idle")
        self.assertFalse(self.window.status_page.isHidden())
        self.window.receiver_ready = False
        self.window.state_changed("idle")
        self.assertEqual(self.window.status_page.title.text(), "No Tuner Connected")
        self.assertFalse(self.window.setup_button.isHidden())
        self.assertTrue(self.window.retry_button.isHidden())
        self.window.receiver_ready = True
        self.player.set_state("error")
        self.assertEqual(self.window.status_page.title.text(), "Playback Ended")
        self.assertTrue(self.window.setup_button.isHidden())
        self.assertFalse(self.window.retry_button.isHidden())
        self.player.connection = self.preferences.connection
        self.player.set_state("loading")
        self.assertEqual(self.window.status_page.title.text(), "Opening Channel…")
        self.assertEqual(self.window.status.text(), "")
        self.assertTrue(self.window.status.isHidden())
        self.player.set_state("stopping")
        self.assertEqual(self.window.status_page.title.text(), "Stopping…")
        self.assertEqual(self.window.status.text(), "")
        self.assertTrue(self.window.status.isHidden())
        self.player.set_state("playing")
        self.assertTrue(self.window.status_page.isHidden())

    def test_status_page_description_does_not_clip_vertically(self):
        self.window.resize(800, 600)
        self.window.show()
        self.window.receiver_ready = False
        self.window.receiver_problem = (
            "Your tuner is unavailable. Check its power and network connection, "
            "then open Preferences to retry."
        )
        self.window.state_changed("idle")
        APP.processEvents()
        desc = self.window.status_page.description
        self.assertFalse(desc.isHidden())
        self.assertGreaterEqual(desc.height(), desc.heightForWidth(desc.width()))

    def test_fullscreen_overlay_auto_hides_and_reveals_on_pointer_movement(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.window.toggle_fullscreen()
        APP.processEvents()
        controls = self.window.controls
        self.assertEqual(controls.objectName(), "osd")
        self.assertIs(controls.parentWidget(), self.window.stage)
        self.assertTrue(controls.isHidden())
        QTest.mouseMove(self.window.video, self.window.video.rect().center())
        APP.sendEvent(self.window.video, QMouseEvent(QEvent.Type.MouseMove, QPointF(10, 10), QPointF(10, 10),
                                                     Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                                     Qt.KeyboardModifier.NoModifier))
        self.assertFalse(controls.isHidden())
        self.assertTrue(self.window.overlay_timer.isActive())
        self.assertLessEqual(controls.geometry().bottom(), self.window.stage.height())
        self.window.video.setFocus()
        with patch.object(controls, "underMouse", return_value=False):
            self.window.hide_overlay()
        QTest.qWait(self.window.FADE_DURATION + 100)
        self.assertTrue(controls.isHidden())
        self.assertEqual(self.window.video.cursor().shape(), Qt.CursorShape.BlankCursor)
        self.window.toggle_fullscreen()
        APP.processEvents()
        self.assertEqual(controls.objectName(), "controlBar")
        self.assertIsNot(controls.parentWidget(), self.window.stage)
        self.assertFalse(controls.isHidden())
        self.assertNotEqual(self.window.video.cursor().shape(), Qt.CursorShape.BlankCursor)

    def test_fullscreen_volume_feedback_uses_floating_controls(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.window.toggle_fullscreen()
        controls = self.window.controls
        self.assertTrue(controls.isHidden())
        before = len(self.core.commands)
        self.window.video.setFocus()
        QTest.keyClick(self.window.video, Qt.Key.Key_Right)
        self.assertFalse(controls.isHidden())
        self.assertTrue(self.window.overlay_timer.isActive())
        self.assertFalse(any(command[0] == "osd-overlay" for command in self.core.commands[before:]))

    def test_fullscreen_time_shift_feedback_uses_floating_controls_and_stays_while_paused(self):
        self.player.timeshift_engine = Mock()
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.window.toggle_fullscreen()
        controls = self.window.controls
        self.assertTrue(controls.isHidden())
        before = len(self.core.commands)
        paused = {"available": True, "enabled": True, "paused": True,
                  "behind_live_seconds": 30, "available_seconds": 120, "reveal": True}
        self.player._handle_timeshift(self.player.generation, paused)
        self.assertFalse(controls.isHidden())
        self.window.video.setFocus()
        with patch.object(controls, "underMouse", return_value=False):
            self.window.hide_overlay()
            self.assertFalse(controls.isHidden())
            self.player._handle_timeshift(self.player.generation, {**paused, "paused": False, "reveal": True})
            self.window.hide_overlay()
        APP.processEvents()
        QTest.qWait(self.window.FADE_DURATION + 100)
        self.assertTrue(controls.isHidden())
        self.assertFalse(any(command[0] == "osd-overlay" for command in self.core.commands[before:]))
        self.player.timeshift_engine = None

    def test_paused_position_expiry_warning_is_shown_in_controls(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.player._handle_timeshift(self.player.generation, {
            "available": True, "enabled": True, "paused": True, "behind_live_seconds": 30,
            "available_seconds": 120, "warning": "Paused position will expire soon",
            "position_expires_seconds": 20})
        self.assertIn("Paused position will expire soon (20s)", self.window.timeshift_label.text())

    def test_time_shift_timeline_seeks_relative_to_live(self):
        engine = Mock()
        self.player.timeshift_engine = engine
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.player._handle_timeshift(self.player.generation, {
            "available": True, "enabled": True, "paused": False,
            "behind_live_seconds": 30, "available_seconds": 120})
        self.assertFalse(self.window.timeline_row.isHidden())
        self.assertAlmostEqual(self.window.timeline.fraction(), 0.75)
        timeline = self.window.timeline
        for fraction, expected in ((0.25, -60), (1.0, 30), (0.0, -90)):
            x = round(7 + (timeline.width() - 14) * fraction)
            QTest.mouseClick(timeline, Qt.MouseButton.LeftButton,
                             pos=QPoint(x, timeline.height() // 2))
            self.assertEqual(engine.request.call_args.args[0], "seek")
            self.assertAlmostEqual(engine.request.call_args.args[1], expected, delta=1)
        self.player._handle_timeshift(self.player.generation, {
            "available": True, "enabled": True, "paused": False,
            "behind_live_seconds": 0, "available_seconds": 120})
        self.assertTrue(self.window.live_button.property("live"))
        self.assertEqual(self.window.timeshift_label.text(), "Live")
        self.player.timeshift_engine = None

    def test_runtime_audio_and_subtitle_switching_from_control_bar(self):
        items = [
            {"type": "video", "id": 1, "codec": "h264", "demux-w": 1920, "demux-h": 1080},
            {"type": "audio", "id": 2, "codec": "mp2", "lang": "deu", "visual-impaired": False,
             "hearing-impaired": False, "external": False, "src-id": 301, "demux-channel-count": 2},
            {"type": "audio", "id": 3, "codec": "ac3", "lang": "eng", "visual-impaired": False,
             "hearing-impaired": False, "external": False, "src-id": 302, "demux-channel-count": 6},
            {"type": "sub", "id": 5, "codec": "dvb_subtitle", "lang": "deu", "hearing-impaired": False,
             "external": False, "src-id": 401},
        ]
        self.player.play(self.preferences.connection, "")
        self.player._handle_tracks(self.player.generation, items)
        self.player.set_state("playing")
        APP.processEvents()
        self.assertTrue(self.window.tracks_button.isEnabled())
        self.assertEqual(self.window.tracks_button.text(), "Tracks")
        actions = [a for a in self.window.tracks_menu.actions() if a.isCheckable()]
        # 2 audio tracks + Off + 1 subtitle track
        self.assertEqual(len(actions), 4)
        self.assertTrue(actions[0].isChecked())
        self.assertTrue(actions[2].isChecked())
        # Switch to English Dolby 5.1 without reloading stream
        before = len(self.core.commands)
        actions[1].trigger()
        self.assertIn(("set", "aid", 3), self.core.commands[before:])
        self.assertFalse(any(cmd[0] in ("loadfile", "stop") for cmd in self.core.commands[before:]))
        self.assertEqual(self.player.selected_audio_pid, 302)
        # Enable German DVB subtitles
        actions = [a for a in self.window.tracks_menu.actions() if a.isCheckable()]
        actions[3].trigger()
        self.assertIn(("set", "sid", 5), self.core.commands[before:])
        self.assertEqual(self.window.tracks_button.text(), "Tracks · CC")
        # Turn subtitles back off
        actions = [a for a in self.window.tracks_menu.actions() if a.isCheckable()]
        actions[2].trigger()
        self.assertIn(("set", "sid", "no"), self.core.commands[before:])
        self.assertEqual(self.window.tracks_button.text(), "Tracks")

    def test_playback_preferences_save_persists_and_updates_player(self):
        self.assertTrue(self.window.save_playback(True, True, True))
        saved = load_preferences(self.path)
        self.assertTrue(saved.hardware_decoding)
        self.assertTrue(saved.prefer_surround)
        self.assertTrue(saved.include_accessibility_audio)
        self.assertTrue(self.player.hardware_decoding)
        self.assertTrue(self.player.prefer_surround)
        self.assertTrue(self.player.include_accessibility_audio)
        self.assertIn(("set", "audio-channels", "auto-safe"), self.core.commands)

    def test_numeric_zapping_and_last_channel_toggle(self):
        self.window.local_backend.playback.side_effect = lambda uuid, name: (
            Connection(channel_uuid=uuid, channel_name=name), ""
        )
        entries = [("a" * 32, "ARD HD"), ("b" * 32, "ZDF HD"), ("c" * 32, "Arte HD")]
        self.window.set_catalogue(entries)
        self.window.select_favourite(0)
        self.window.show()
        self.window.activateWindow()
        self.window.video.setFocus()
        APP.processEvents()

        # Typing '3' shows zap OSD and Enter commits immediately to Arte HD.
        QTest.keyClick(self.window.video, Qt.Key.Key_3)
        self.assertFalse(self.window.zap_osd.isHidden())
        self.assertEqual(self.window.zap_osd.text(), "3 · Arte HD")
        self.assertTrue(self.window.zap_timer.isActive())
        QTest.keyClick(self.window.video, Qt.Key.Key_Return)
        self.assertTrue(self.window.zap_osd.isHidden())
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)
        self.assertEqual(self.window.previous_channel_uuid, "a" * 32)

        # Backspace returns to previous channel (ARD HD), and L toggles back to Arte HD.
        QTest.keyClick(self.window.video, Qt.Key.Key_Backspace)
        self.assertEqual(self.window.channel_selector.currentIndex(), 0)
        QTest.keyClick(self.window.video, Qt.Key.Key_L)
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)

        # Escape cancels numeric entry without tuning.
        QTest.keyClick(self.window.video, Qt.Key.Key_9)
        self.assertEqual(self.window.zap_osd.text(), "9 · No channel")
        QTest.keyClick(self.window.video, Qt.Key.Key_Escape)
        self.assertTrue(self.window.zap_osd.isHidden())
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)

        # Out-of-range commit shows a toast and preserves current channel.
        QTest.keyClick(self.window.video, Qt.Key.Key_9)
        self.window.commit_zap()
        self.assertIn("not in your favourites", self.window.toast.text())
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)

    def test_multimedia_next_and_previous_track_keys_step_favourites(self):
        self.window.local_backend.playback.side_effect = lambda uuid, name: (
            Connection(channel_uuid=uuid, channel_name=name), ""
        )
        entries = [("a" * 32, "ARD HD"), ("b" * 32, "ZDF HD"), ("c" * 32, "Arte HD")]
        self.window.set_catalogue(entries)
        self.window.select_favourite(0)
        self.window.show()
        self.window.activateWindow()
        self.window.video.setFocus()
        APP.processEvents()

        # Next track steps forward through favourites and wraps around.
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaNext)
        self.assertEqual(self.window.channel_selector.currentIndex(), 1)
        self.assertEqual(self.window.previous_channel_uuid, "a" * 32)
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaNext)
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaNext)
        self.assertEqual(self.window.channel_selector.currentIndex(), 0)

        # Previous track steps backward and wraps from first to last.
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaPrevious)
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)

        # Media track keys work even when another main-window control has focus.
        self.window.volume.setFocus()
        APP.processEvents()
        QTest.keyClick(self.window.volume, Qt.Key.Key_MediaPrevious)
        self.assertEqual(self.window.channel_selector.currentIndex(), 1)
        self.window.channel_selector.setFocus()
        APP.processEvents()
        QTest.keyClick(self.window.channel_selector, Qt.Key.Key_MediaNext)
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)

        # Pending numeric zap is cancelled when stepping with media keys.
        self.window.video.setFocus()
        QTest.keyClick(self.window.video, Qt.Key.Key_1)
        self.assertTrue(self.window.zap_timer.isActive())
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaPrevious)
        self.assertFalse(self.window.zap_timer.isActive())
        self.assertEqual(self.window.zap_digits, "")
        self.assertEqual(self.window.channel_selector.currentIndex(), 1)

        # Fullscreen overlay reveals on media track channel change.
        self.player.set_state("playing")
        self.window.toggle_fullscreen()
        self.assertTrue(self.window.controls.isHidden())
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaNext)
        self.assertFalse(self.window.controls.isHidden())
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)

        # Ignored while Preferences is blocking playback, and safe on empty favourites.
        self.window.settings_dialog = Mock(is_busy=Mock(return_value=True))
        self.assertFalse(self.window.media_state()["can_switch"])
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaNext)
        self.assertEqual(self.window.channel_selector.currentIndex(), 2)
        self.window.settings_dialog = None
        self.window.set_catalogue([])
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaNext)
        QTest.keyClick(self.window.video, Qt.Key.Key_MediaPrevious)
        self.assertEqual(self.window.channel_selector.currentIndex(), -1)

    def test_stream_and_signal_info_overlay_toggle_and_formatting(self):
        from satip_desktop.receiver import format_input_status
        rel = format_input_status([{"input": "SAT>IP #1", "subs": 1, "signal": 52428, "signal_scale": 1,
                                    "snr": 49151, "snr_scale": 1, "bps": 8_500_000, "ber": 0, "unc": 0}])
        self.assertEqual(rel["signal"], "80%")
        self.assertEqual(rel["snr"], "75%")
        self.assertEqual(rel["input_bitrate"], "8.50 Mbps")
        db = format_input_status([{"subs": 1, "signal": -45200, "signal_scale": 2,
                                   "snr": 14300, "snr_scale": 2}])
        self.assertEqual(db["signal"], "-45.2 dBm")
        self.assertEqual(db["snr"], "14.3 dB")

        self.core.video_codec_name = "h264"
        self.core.video_params = {"w": 1920, "h": 1080}
        self.core.estimated_vf_fps = 50.0
        self.core.video_bitrate = 7_200_000
        self.core.hwdec_current = "vaapi"
        self.core.audio_codec_name = "ac3"
        self.core.audio_params = {"channel-count": 6}
        self.core.audio_bitrate = 448_000
        self.core.frame_drop_count = 1
        self.core.decoder_frame_drop_count = 0
        self.core.demuxer_cache_duration = 2.4
        self.window.local_backend.running = True
        self.window.local_backend.api.return_value.grid.return_value = [
            {"subs": 1, "signal": 52428, "signal_scale": 1, "snr": 14300, "snr_scale": 2, "bps": 8_500_000}
        ]
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.window.show()
        self.window.activateWindow()
        self.window.video.setFocus()
        APP.processEvents()

        QTest.keyClick(self.window.video, Qt.Key.Key_I)
        self.assertFalse(self.window.stream_info.isHidden())
        if self.window._info_worker is not None:
            self.window._info_worker.join(timeout=2)
        for _ in range(4):
            APP.processEvents()
        self.assertIn("H264", self.window.stream_info.values["video"].text())
        self.assertIn("1920×1080", self.window.stream_info.values["video"].text())
        self.assertEqual(self.window.stream_info.values["decoder"].text(), "Hardware (vaapi)")
        self.assertIn("5.1", self.window.stream_info.values["audio"].text())
        self.assertEqual(self.window.stream_info.values["signal"].text(), "80%")
        self.assertEqual(self.window.stream_info.values["snr"].text(), "14.3 dB")

        QTest.keyClick(self.window.video, Qt.Key.Key_I)
        self.assertTrue(self.window.stream_info.isHidden())
        self.assertFalse(self.window.info_timer.isActive())

    def test_without_bundled_backend_watch_is_disabled_and_no_remote_fallback(self):
        self.window.local_backend = None
        self.window.state_changed("idle")
        self.assertFalse(self.window.retry_button.isEnabled())
        self.window.play()
        self.assertIn("bundled", self.window.status.text())
        self.assertEqual(self.player.state, "idle")

    def test_programme_label_elides_and_escapes_broadcast_tooltip(self):
        text = "20:15–21:45 · " + "Programme " * 100
        self.window.programme.set_programme(text, "Next: <b>Broadcast title</b>")
        self.assertNotEqual(self.window.programme.text(), text)
        self.assertIn("&lt;b&gt;", self.window.programme.toolTip())
        self.assertEqual(self.window.programme.accessibleDescription(), text)

    def test_watch_uses_private_protocol_and_async_track_policy(self):
        self.window.password = "session-secret"
        self.window.play()
        self.assertEqual(self.player.state, "loading")
        self.assertTrue(self.window.retry_button.isHidden())
        self.assertIn(("loadfile", "satiptv://1", "replace"), self.core.commands)
        self.assertNotIn("session-secret", repr(self.core.commands))
        self.player._event.emit("loaded", 0)
        APP.processEvents()
        self.player.track_thread.join(timeout=2)
        QTest.qWait(100)
        for _ in range(4):
            APP.processEvents()
        self.assertEqual(self.player.state, "playing")
        self.assertIn(("set", "aid", 2), self.core.commands)
        self.assertIn(("set", "pause", False), self.core.commands)
        self.assertFalse(any(command[0] == "osd-overlay" for command in self.core.commands))
        self.player.stop()
        APP.processEvents()
        self.assertEqual(self.player.state, "idle")
        self.assertEqual(self.player.password, "")

    def test_cancel_discards_old_tracks_and_tune_timeout_stops(self):
        self.player.play(self.preferences.connection, "private")
        old_generation = self.player.generation
        self.player.stop()
        self.player._tracks.emit(old_generation, tracks())
        APP.processEvents()
        self.assertNotIn(("set", "pause", False), self.core.commands)
        self.player.play(self.preferences.connection, "private")
        self.player.timeout.timeout.emit()
        APP.processEvents()
        self.assertIn("timed out", self.window.status.text())
        self.assertIn(("stop",), self.core.commands)

    def test_keyboard_focus_does_not_override_volume_widget(self):
        self.window.video.setFocus()
        APP.processEvents()
        QTest.keyClick(self.window.video, Qt.Key.Key_Right)
        self.assertEqual(self.window.volume.value(), 65)
        self.window.volume.setFocus()
        QTest.keyClick(self.window.volume, Qt.Key.Key_Right)
        self.assertEqual(self.window.volume.value(), 66)  # Native slider step, not video's +5.
        self.window.video.setFocus()
        QTest.keyClick(self.window.video, Qt.Key.Key_M)
        self.assertTrue(self.window.mute.isChecked())

    def test_stop_timeout_requires_restart_and_late_events_do_not_reenable_watch(self):
        self.player.play(self.preferences.connection, "private")
        self.player.stop()
        self.player.stop_deadline.timeout.emit()
        self.player._event.emit("ended", 2)
        self.player._result.emit(self.player.generation, "stopped")
        APP.processEvents()
        self.assertEqual(self.player.state, "broken")
        self.assertFalse(self.window.retry_button.isEnabled())
        self.assertIn("restart", self.window.status.text())

    def test_stale_native_end_event_cannot_cancel_new_channel(self):
        self.player.play(self.preferences.connection, "private")
        old = self.player.generation
        self.player.stop()
        APP.processEvents()
        self.player.play(self.preferences.connection, "private")
        self.player._native_event.emit("ended", 2, old)
        APP.processEvents()
        self.assertEqual(self.player.state, "loading")

    def test_saved_volume_and_mute_are_applied_before_each_load(self):
        self.window.volume.setValue(31)
        self.window.mute.setChecked(True)
        before = len(self.core.commands)
        self.window.play()
        commands = self.core.commands[before:]
        load = next(index for index, command in enumerate(commands) if command[0] == "loadfile")
        self.assertIn(("set", "volume", 31), commands[:load])
        self.assertIn(("set", "mute", True), commands[:load])

    def test_fullscreen_hides_controls_and_escape_restores_window(self):
        self.window.video.setFocus()
        QTest.keyClick(self.window.video, Qt.Key.Key_F11)
        APP.processEvents()
        self.assertTrue(self.window.isFullScreen())
        self.assertTrue(self.window.controls.isHidden())
        QTest.keyClick(self.window.video, Qt.Key.Key_Escape)
        APP.processEvents()
        self.assertFalse(self.window.isFullScreen())
        self.assertFalse(self.window.controls.isHidden())

    def test_shutdown_frees_surface_then_terminates_and_saves_settings(self):
        self.window.volume.setValue(37)
        self.window.close()
        self.assertTrue(self.window.video.stopped)
        self.player.shutdown_thread.join(timeout=2)
        for _ in range(4):
            APP.processEvents()
        self.assertTrue(self.core.terminated)
        self.assertTrue(self.window.shutdown_complete)
        self.assertEqual(load_preferences(self.path).volume, 37)
        self.assertNotIn("password", self.path.read_text())

    def test_framebuffer_uses_physical_pixels(self):
        self.assertEqual(framebuffer_size(800, 450, 2), (1600, 900))
        self.assertEqual(framebuffer_size(801, 451, 1.25), (1001, 564))
        self.assertEqual(framebuffer_size(0, 0, 1), (1, 1))

    def test_restart_restores_saved_channels_only_after_tuner_is_available(self):
        backend = Mock(directory=Path(self.directory.name))
        backend.playback.return_value = (self.preferences.connection, "playback-password")
        self.window.local_backend = backend
        (backend.directory / "channels.json").write_text(json.dumps({"channels": [("a" * 32, "Saved TV")]}))
        with patch("satip_desktop.receiver.Receiver") as receiver, \
                patch("satip_desktop.resources.appdir", return_value=backend.directory):
            receiver.return_value.selection.return_value = {"url": "http://receiver/desc.xml",
                                                            "frontend": "tuner", "position": 2}
            receiver.return_value.connect.return_value = {"tuners": [("tuner", "My tuner")]}
            self.window.restore_receiver()
            self.window.backend_worker.join(timeout=2)
            APP.processEvents()
            receiver.return_value.remember.assert_called_once_with("tuner", "My tuner", 2)
        self.assertTrue(self.window.receiver_ready)
        for _ in range(4):
            APP.processEvents()
        self.assertEqual(self.player.state, "loading")
        self.assertTrue(self.window.retry_button.isHidden())
        self.assertEqual(self.window.channel_selector.currentText(), "Saved TV")
        self.assertEqual(self.window.password, "playback-password")

    def test_missing_tuner_at_restart_keeps_watch_disabled_even_after_video_ready(self):
        backend = Mock(directory=Path(self.directory.name))
        self.window.local_backend = backend
        with patch("satip_desktop.receiver.Receiver") as receiver, \
                patch("satip_desktop.resources.appdir", return_value=backend.directory):
            receiver.return_value.selection.return_value = {"url": "http://receiver/desc.xml", "frontend": "saved"}
            receiver.return_value.connect.return_value = {"tuners": [("other", "Another tuner")]}
            self.window.restore_receiver()
            self.window.backend_worker.join(timeout=2)
            APP.processEvents()
        self.player.ready.emit()
        self.assertFalse(self.window.retry_button.isEnabled())
        self.assertTrue(self.window.receiver_button.isEnabled())
        self.assertIn("unavailable", self.window.status.text())
        backend.playback.assert_not_called()

    def _reach_playing(self):
        self.player._event.emit("loaded", 0)
        APP.processEvents()
        self.player.track_thread.join(timeout=2)
        for _ in range(4):
            APP.processEvents()
        if self.player.cache_thread is not None:
            self.player.cache_thread.join(timeout=2)
        for _ in range(4):
            APP.processEvents()
        self.assertEqual(self.player.state, "playing")

    def test_live_drop_shows_reconnecting_toast_and_recovers_without_error_page(self):
        self.window.password = "session-secret"
        self.window.play()
        self._reach_playing()
        self.player._result.emit(self.player.generation, "stream-error")
        for _ in range(4):
            APP.processEvents()
        self.assertEqual(self.player.state, "reconnecting")
        self.assertEqual(self.window.status_page.title.text(), "Reconnecting…")
        self.assertEqual(self.window.status.text(), "Reconnecting to channel (attempt 1 of 3)…")
        self.assertEqual(self.window.toast.text(), "Reconnecting to channel (attempt 1 of 3)…")
        self.assertTrue(self.window.toast.isVisible())
        self.assertTrue(self.window.retry_button.isHidden())
        self.assertTrue(self.window.receiver_button.isEnabled())
        self.player.recovery_timer.timeout.emit()
        APP.processEvents()
        self.assertEqual(self.player.state, "loading")
        self.assertEqual(self.window.status.text(), "Reconnecting to channel (attempt 1 of 3)…")
        self._reach_playing()
        self.assertTrue(self.window.status_page.isHidden())
        self.assertTrue(self.window.retry_button.isHidden())

    def test_retry_exhaustion_shows_error_page_and_retry_playback_button(self):
        self.window.password = "session-secret"
        self.window.play()
        self._reach_playing()
        expected_delays = (1000, 2000, 4000)
        for attempt, delay in enumerate(expected_delays, start=1):
            self.player._handle_event("ended", 4)
            APP.processEvents()
            self.assertEqual(self.player.state, "reconnecting")
            self.assertEqual(self.player.recovery_timer.interval(), delay)
            self.assertEqual(self.window.toast.text(), f"Reconnecting to channel (attempt {attempt} of 3)…")
            self.assertTrue(self.window.retry_button.isHidden())
            self.player.recovery_timer.timeout.emit()
            APP.processEvents()
            self.assertEqual(self.player.state, "loading")
        self.player._handle_event("ended", 4)
        APP.processEvents()
        self.assertEqual(self.player.state, "error")
        self.assertEqual(self.window.status_page.title.text(), "Playback Ended")
        self.assertFalse(self.window.retry_button.isHidden())
        self.assertTrue(self.window.retry_button.isEnabled())
        self.window.retry_button.click()
        self.assertEqual(self.player.state, "loading")
        self.assertTrue(self.window.retry_button.isHidden())

    def test_channel_switch_cancels_reconnection_backoff_immediately(self):
        self.window.local_backend.playback.side_effect = lambda uuid, name: (
            Connection(channel_uuid=uuid, channel_name=name), "private")
        self.window.set_catalogue([("a" * 32, "Channel A"), ("b" * 32, "Channel B")])
        self.window.play()
        self._reach_playing()
        self.player._handle_event("ended", 4)
        APP.processEvents()
        self.assertEqual(self.player.state, "reconnecting")
        self.assertTrue(self.player.recovery_timer.isActive())
        self.window.channel_selector.setCurrentIndex(1)
        APP.processEvents()
        self.assertFalse(self.player.recovery_timer.isActive())
        self.assertEqual(self.player.state, "loading")
        self.assertEqual(self.player.connection.channel_uuid, "b" * 32)
        self.assertEqual(self.player.recovery_attempt, 0)

    def test_opening_preferences_cancels_reconnection_backoff_immediately(self):
        self.window.password = "session-secret"
        self.window.play()
        self._reach_playing()
        self.player._handle_event("ended", 4)
        APP.processEvents()
        self.assertEqual(self.player.state, "reconnecting")
        self.assertTrue(self.player.recovery_timer.isActive())
        before_loads = sum(cmd[0] == "loadfile" for cmd in self.core.commands)
        with patch("satip_desktop.receiver_gui.ReceiverDialog") as dialog, \
                patch("satip_desktop.resources.appdir", return_value=Path(self.directory.name)):
            self.window.configure_receiver()
            self._finish_mock_settings(dialog.return_value, QDialog.DialogCode.Rejected)
        self.assertFalse(self.player.recovery_timer.isActive())
        self.assertEqual(self.player.state, "error")
        self.assertFalse(self.window.retry_button.isHidden())
        self.assertEqual(sum(cmd[0] == "loadfile" for cmd in self.core.commands), before_loads)

    def test_closing_window_cancels_reconnection_backoff_cleanly(self):
        self.window.password = "session-secret"
        self.window.play()
        self._reach_playing()
        self.player._handle_event("ended", 4)
        APP.processEvents()
        self.assertEqual(self.player.state, "reconnecting")
        self.assertTrue(self.player.recovery_timer.isActive())
        self.window.close()
        self.assertFalse(self.player.recovery_timer.isActive())
        self.assertIsNone(self.player._recovery_target)

    def test_media_state_and_media_seek_expose_active_timeshift(self):
        self.player.connection = self.preferences.connection
        self.player.set_state("playing")
        self.player.timeshift_status = {"enabled": False, "available": True, "paused": False}
        state = self.window.media_state()
        self.assertFalse(state["can_seek"])
        self.assertEqual(state["position_us"], 0)
        self.assertEqual(state["length_us"], 0)
        with patch.object(self.player, "timeshift_action") as action:
            self.assertFalse(self.window.media_seek(-15.0))
            action.assert_not_called()

        self.player.timeshift_status = {
            "enabled": True,
            "available": True,
            "paused": True,
            "timeline_seconds": 120.0,
            "available_seconds": 120.0,
            "behind_live_seconds": 30.0,
        }
        state = self.window.media_state()
        self.assertTrue(state["can_seek"])
        self.assertEqual(state["length_us"], 120_000_000)
        self.assertEqual(state["position_us"], 90_000_000)
        with patch.object(self.player, "timeshift_action") as action:
            self.assertTrue(self.window.media_seek(-15.0))
            action.assert_called_once_with("seek", -15.0)
            self.assertFalse(self.window.media_seek(0))
            self.assertFalse(self.window.media_seek(float("nan")))

    def test_tv_guide_shortcut_button_popover_and_stay_open_tuning(self):
        self.assertFalse(self.window.guide_button.isEnabled())
        self.window.local_backend.playback.side_effect = lambda uuid, name: (
            Connection(channel_uuid=uuid, channel_name=name), "private")
        self.window.set_catalogue([("a" * 32, "Das Erste HD"), ("b" * 32, "ZDF HD")])
        self.assertTrue(self.window.guide_button.isEnabled())
        now = time.time()
        self.window.guide.cache["a" * 32] = [{
            "start": now - 300, "stop": now + 900, "title": "Tagesschau",
            "subtitle": "Abendausgabe", "description": "Evening news headlines.", "genre": [0x20],
        }]
        self.window.guide.cache["b" * 32] = [{
            "start": now - 300, "stop": now + 900, "title": "heute",
            "description": "Main news bulletin.", "genre": [0x20],
        }]
        self.window.guide.publish()

        # Typing 'g' in the sidebar search box must not hijack text input.
        self.window.set_sidebar_visible(True)
        self.window.search.setFocus()
        APP.processEvents()
        QTest.keyClick(self.window.search, Qt.Key.Key_G)
        self.assertEqual(self.window.search.text(), "g")
        self.assertIsNone(self.window.guide_dialog)
        self.window.search.clear()

        # Pressing G on the video opens the modeless TV Guide.
        self.window.video.setFocus()
        APP.processEvents()
        QTest.keyClick(self.window.video, Qt.Key.Key_G)
        APP.processEvents()
        self.assertIsNotNone(self.window.guide_dialog)
        self.assertTrue(self.window.guide_dialog.isVisible())

        # Tuning from the guide switches channels while keeping the guide open.
        self.window.guide_dialog.timeline.select_channel("b" * 32)
        self.window.guide_dialog.details.watch_button.click()
        APP.processEvents()
        self.assertEqual(self.window.channel_selector.currentData(), "b" * 32)
        self.assertEqual(self.window.guide_dialog.active_channel, "b" * 32)
        self.assertTrue(self.window.guide_dialog.isVisible())

        # Clicking the control bar TV Guide button toggles it closed.
        self.window.guide_button.click()
        APP.processEvents()
        self.assertFalse(self.window.guide_dialog.isVisible())

        # Clicking the programme line shows synopsis in Now/Next popover, and its button opens the TV Guide.
        self.window.guide.events = self.window.guide.cache["a" * 32]
        self.window.show_programme_popover()
        APP.processEvents()
        self.assertTrue(self.window.programme_popover.isVisible())
        self.assertIn("Evening news headlines.", self.window.programme_popover.synopsis.text())
        self.window.programme_popover.guide_button.click()
        APP.processEvents()
        self.assertFalse(self.window.programme_popover.isVisible())
        self.assertTrue(self.window.guide_dialog.isVisible())

    def test_set_catalogue_fast_refreshes_sidebar_programmes_on_startup(self):
        now = time.time()
        programmes = {
            "a" * 32: [{"title": "Tagesschau", "start": now - 100, "stop": now + 900}],
            "b" * 32: [{"title": "heute", "start": now - 100, "stop": now + 900}],
            "c" * 32: [{"title": "arte Journal", "start": now - 100, "stop": now + 900}],
        }
        self.window.local_backend.api.return_value.request.side_effect = (
            lambda _endpoint, **kwargs: {"entries": programmes.get(kwargs.get("channel"), [])}
        )
        with patch("satip_desktop.epg.time.monotonic", return_value=10.0):
            self.window.set_catalogue([
                ("a" * 32, "Das Erste HD"),
                ("b" * 32, "ZDF HD"),
                ("c" * 32, "arte HD"),
            ])
            for _ in range(6):
                if self.window.guide.worker is not None:
                    self.window.guide.worker.join(2)
                APP.processEvents()
        selector = self.window.channel_selector
        self.assertEqual(selector.itemData(0, PROGRAMME_ROLE), "Tagesschau")
        self.assertEqual(selector.itemData(1, PROGRAMME_ROLE), "heute")
        self.assertEqual(selector.itemData(2, PROGRAMME_ROLE), "arte Journal")

