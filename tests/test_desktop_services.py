import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject
from PySide6.QtDBus import QDBusMessage, QDBusObjectPath

from satip_desktop.desktop_services import ScreenInhibitor, RootAdaptor, MprisService, track_path


class DesktopServiceTests(unittest.TestCase):
    def setUp(self):
        self.bus = Mock()
        self.bus.isConnected.return_value = True
        self.connection_patch = patch("satip_desktop.desktop_services.QDBusConnection")
        self.connection = self.connection_patch.start()
        self.addCleanup(self.connection_patch.stop)
        self.connection.connectToBus.return_value = self.bus
        self.watcher_patch = patch("satip_desktop.desktop_services.QDBusPendingCallWatcher")
        self.watcher_type = self.watcher_patch.start()
        self.addCleanup(self.watcher_patch.stop)
        self.watcher = self.watcher_type.return_value
        self.inhibitor = ScreenInhibitor()
        self.addCleanup(self.inhibitor.release)

    def test_inhibition_is_async_and_coalesces_pending_requests(self):
        self.inhibitor.set_active(True)
        self.inhibitor.set_active(True)
        self.bus.asyncCall.assert_called_once()
        self.bus.call.assert_not_called()
        self.assertIs(self.inhibitor.pending, self.watcher)
        self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
        self.inhibitor.completed(self.watcher, self.bus)
        self.assertTrue(self.inhibitor.active)
        self.inhibitor.set_active(False)
        self.assertFalse(self.inhibitor.active)
        self.connection.disconnectFromBus.assert_called()

    def test_failed_inhibition_has_retry_backoff(self):
        with patch("satip_desktop.desktop_services.time.monotonic", return_value=100):
            self.inhibitor.set_active(True)
            self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ErrorMessage
            self.inhibitor.completed(self.watcher, self.bus)
            for _ in range(5):
                self.inhibitor.set_active(True)
            self.bus.asyncCall.assert_called_once()
        with patch("satip_desktop.desktop_services.time.monotonic", return_value=131):
            self.inhibitor.set_active(True)
            self.assertEqual(self.bus.asyncCall.call_count, 2)

    def test_pause_releases_pending_inhibition_and_ignores_late_reply(self):
        self.inhibitor.set_active(True)
        self.inhibitor.set_active(False)
        self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
        self.inhibitor.completed(self.watcher, self.bus)
        self.assertFalse(self.inhibitor.active)
        self.assertIsNone(self.inhibitor.pending)

    def test_disabled_and_disconnected_services_do_not_block(self):
        disabled = ScreenInhibitor(enabled=False)
        disabled.set_active(True)
        self.connection.connectToBus.assert_not_called()
        self.bus.isConnected.return_value = False
        with patch("satip_desktop.desktop_services.time.monotonic", return_value=100):
            self.inhibitor.set_active(True)
            self.inhibitor.set_active(True)
        self.connection.connectToBus.assert_called_once()
        self.bus.asyncCall.assert_not_called()

    def test_mpris_fullscreen_property_is_writable_and_idempotent(self):
        service = QObject()
        service.window = Mock()
        service.window.isFullScreen.return_value = False
        adaptor = RootAdaptor(service)
        adaptor.Fullscreen = True
        service.window.toggle_fullscreen.assert_called_once()
        service.window.isFullScreen.return_value = True
        adaptor.Fullscreen = True
        service.window.toggle_fullscreen.assert_called_once()
        self.assertTrue(adaptor.CanSetFullscreen)

    def test_mpris_metadata_comparison_includes_artwork(self):
        first = {"Metadata": {"mpris:trackid": QDBusObjectPath(track_path("a" * 32)),
                               "xesam:title": "Programme", "xesam:artist": ["TV"]}}
        second = {"Metadata": {**first["Metadata"], "mpris:artUrl": "file:///icon.svg"}}
        self.assertNotEqual(MprisService.comparable(first), MprisService.comparable(second))

    def test_mpris_registration_failure_is_nonfatal(self):
        window = QObject()
        window.media_state = Mock()
        self.connection.sessionBus.return_value = self.bus
        self.bus.registerService.return_value = False
        service = MprisService(window)
        self.assertFalse(service.registered)
        service.refresh()
        service.close()
        window.media_state.assert_not_called()
        self.bus.unregisterObject.assert_called_once()
