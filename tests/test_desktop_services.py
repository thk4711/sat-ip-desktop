import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject
from PySide6.QtDBus import QDBusMessage, QDBusObjectPath

from satip_desktop.desktop_services import (
    MPRIS_PATH,
    PLAYER_INTERFACE,
    PORTAL_INHIBIT_INTERFACE,
    PORTAL_REQUEST_INTERFACE,
    SCREENSAVER_INTERFACE,
    MprisService,
    PlayerAdaptor,
    RootAdaptor,
    ScreenInhibitor,
    track_path,
)


class DesktopServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.bus = Mock()
        self.bus.isConnected.return_value = True
        self.connection_patch = patch("satip_desktop.desktop_services.QDBusConnection")
        self.connection = self.connection_patch.start()
        self.addCleanup(self.connection_patch.stop)
        self.connection.connectToBus.return_value = self.bus
        self.connection.sessionBus.return_value = self.bus
        self.watcher_patch = patch("satip_desktop.desktop_services.QDBusPendingCallWatcher")
        self.watcher_type = self.watcher_patch.start()
        self.addCleanup(self.watcher_patch.stop)
        self.watcher = self.watcher_type.return_value
        self.inhibitor = ScreenInhibitor()
        self.addCleanup(self.inhibitor.release)

    def test_portal_inhibit_is_preferred_async_and_releases_handle(self):
        handle_path = "/org/freedesktop/portal/desktop/request/1_42/satip_abc"
        with patch.object(self.inhibitor, "_call_portal_inhibit", return_value=handle_path) as portal_call:
            self.inhibitor.set_active(True)
            self.inhibitor.set_active(True)
            self.bus.asyncCall.assert_called_once()
            self.bus.call.assert_not_called()
            probe_msg = self.bus.asyncCall.call_args.args[0]
            self.assertEqual(probe_msg.interface(), "org.freedesktop.DBus.Properties")
            self.assertEqual(probe_msg.arguments(), [PORTAL_INHIBIT_INTERFACE, "version"])
            self.assertIs(self.inhibitor.pending, self.watcher)

            self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
            self.inhibitor.completed(self.watcher, self.bus)
            self.assertIsNotNone(self.inhibitor.portal_worker)
            # Duplicate set_active while portal worker is running is coalesced.
            self.inhibitor.set_active(True)
            self.inhibitor.portal_worker.join(timeout=5)
            self.app.processEvents()

            portal_call.assert_called_once()
            self.assertTrue(self.inhibitor.active)
            self.assertEqual(self.inhibitor.backend, "portal")
            self.assertEqual(self.inhibitor.portal_handle, handle_path)

            self.inhibitor.set_active(False)
            self.assertFalse(self.inhibitor.active)
            self.assertIsNone(self.inhibitor.backend)
            close_msg = self.bus.asyncCall.call_args.args[0]
            self.assertEqual(close_msg.path(), handle_path)
            self.assertEqual(close_msg.interface(), PORTAL_REQUEST_INTERFACE)
            self.assertEqual(close_msg.member(), "Close")
            self.connection.disconnectFromBus.assert_called()

    def test_inhibition_falls_back_to_screensaver_when_portal_absent(self):
        self.inhibitor.set_active(True)
        self.assertEqual(self.inhibitor.pending_stage, "portal_probe")
        self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ErrorMessage
        self.inhibitor.completed(self.watcher, self.bus)

        self.assertEqual(self.inhibitor.pending_stage, "screensaver")
        self.assertEqual(self.bus.asyncCall.call_count, 2)
        ss_msg = self.bus.asyncCall.call_args.args[0]
        self.assertEqual(ss_msg.interface(), SCREENSAVER_INTERFACE)
        self.assertEqual(ss_msg.member(), "Inhibit")

        self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
        self.inhibitor.completed(self.watcher, self.bus)
        self.assertTrue(self.inhibitor.active)
        self.assertEqual(self.inhibitor.backend, "screensaver")
        self.inhibitor.set_active(False)
        self.assertFalse(self.inhibitor.active)
        self.connection.disconnectFromBus.assert_called()

    def test_portal_call_failure_falls_back_to_screensaver(self):
        with patch.object(self.inhibitor, "_call_portal_inhibit", return_value=""):
            self.inhibitor.set_active(True)
            self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
            self.inhibitor.completed(self.watcher, self.bus)
            self.inhibitor.portal_worker.join(timeout=5)
            self.app.processEvents()

        self.assertEqual(self.inhibitor.pending_stage, "screensaver")
        self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
        self.inhibitor.completed(self.watcher, self.bus)
        self.assertTrue(self.inhibitor.active)
        self.assertEqual(self.inhibitor.backend, "screensaver")

    def test_failed_inhibition_has_retry_backoff(self):
        with patch("satip_desktop.desktop_services.time.monotonic", return_value=100):
            self.inhibitor.set_active(True)
            self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ErrorMessage
            # Portal probe fails -> falls back to ScreenSaver.
            self.inhibitor.completed(self.watcher, self.bus)
            # ScreenSaver also fails -> backoff engages.
            self.inhibitor.completed(self.watcher, self.bus)
            self.assertEqual(self.bus.asyncCall.call_count, 2)
            for _ in range(5):
                self.inhibitor.set_active(True)
            self.assertEqual(self.bus.asyncCall.call_count, 2)
        with patch("satip_desktop.desktop_services.time.monotonic", return_value=131):
            self.inhibitor.set_active(True)
            self.assertEqual(self.bus.asyncCall.call_count, 3)

    def test_pause_releases_pending_inhibition_and_ignores_late_reply(self):
        self.inhibitor.set_active(True)
        self.inhibitor.set_active(False)
        self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
        self.inhibitor.completed(self.watcher, self.bus)
        self.assertFalse(self.inhibitor.active)
        self.assertIsNone(self.inhibitor.pending)

    def test_pause_during_portal_worker_ignores_late_portal_handle(self):
        with patch.object(self.inhibitor, "_call_portal_inhibit", return_value="/org/freedesktop/portal/desktop/request/1/t"):
            self.inhibitor.set_active(True)
            self.watcher.reply.return_value.type.return_value = QDBusMessage.MessageType.ReplyMessage
            self.inhibitor.completed(self.watcher, self.bus)
            worker = self.inhibitor.portal_worker
            self.inhibitor.set_active(False)
            worker.join(timeout=5)
            self.app.processEvents()
        self.assertFalse(self.inhibitor.active)
        self.assertIsNone(self.inhibitor.portal_handle)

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

    def test_mpris_metadata_comparison_includes_artwork_and_length(self):
        first = {"Metadata": {"mpris:trackid": QDBusObjectPath(track_path("a" * 32)),
                               "xesam:title": "Programme", "xesam:artist": ["TV"]}}
        second = {"Metadata": {**first["Metadata"], "mpris:artUrl": "file:///icon.svg"}}
        third = {"Metadata": {**first["Metadata"], "mpris:length": 120_000_000}}
        self.assertNotEqual(MprisService.comparable(first), MprisService.comparable(second))
        self.assertNotEqual(MprisService.comparable(first), MprisService.comparable(third))

    def test_mpris_exposes_timeshift_position_and_seeking(self):
        state = {
            "channel_uuid": "a" * 32,
            "channel": "ARD HD",
            "title": "Tagesschau",
            "art": "",
            "status": "Playing",
            "volume": 0.6,
            "can_switch": True,
            "can_play": False,
            "can_pause": True,
            "can_seek": False,
            "position_us": 0,
            "length_us": 0,
        }
        window = QObject()
        window.media_state = Mock(side_effect=lambda: dict(state))
        window.media_seek = Mock(return_value=True)
        self.bus.registerObject.return_value = True
        self.bus.registerService.return_value = True
        service = MprisService(window)
        adaptor = PlayerAdaptor(service)

        # Live without active time-shift archive: not seekable.
        self.assertFalse(adaptor.CanSeek)
        self.assertEqual(adaptor.Position, 0)
        self.assertNotIn("mpris:length", adaptor.Metadata)
        adaptor.Seek(-30_000_000)
        window.media_seek.assert_not_called()

        # Activate local time shifting: 120s retained, 30s behind live -> position 90s.
        state.update(can_seek=True, length_us=120_000_000, position_us=90_000_000)
        service.refresh()
        self.assertTrue(adaptor.CanSeek)
        self.assertEqual(adaptor.Position, 90_000_000)
        self.assertEqual(adaptor.Metadata["mpris:length"], 120_000_000)

        # Relative Seek emits Seeked and forwards delta in seconds.
        self.bus.send.reset_mock()
        adaptor.Seek(-30_000_000)
        window.media_seek.assert_called_once_with(-30.0)
        seeked_msg = self.bus.send.call_args.args[0]
        self.assertEqual(seeked_msg.path(), MPRIS_PATH)
        self.assertEqual(seeked_msg.interface(), PLAYER_INTERFACE)
        self.assertEqual(seeked_msg.member(), "Seeked")
        self.assertEqual(seeked_msg.arguments(), [60_000_000])

        # SetPosition validates trackid and bounds.
        window.media_seek.reset_mock()
        self.bus.send.reset_mock()
        adaptor.SetPosition(QDBusObjectPath("/org/satip_desktop/channel/wrong"), 40_000_000)
        adaptor.SetPosition(QDBusObjectPath(track_path("a" * 32)), -5)
        adaptor.SetPosition(QDBusObjectPath(track_path("a" * 32)), 200_000_000)
        window.media_seek.assert_not_called()

        adaptor.SetPosition(QDBusObjectPath(track_path("a" * 32)), 45_000_000)
        window.media_seek.assert_called_once_with(-45.0)
        self.assertEqual(self.bus.send.call_args.args[0].arguments(), [45_000_000])

    def test_mpris_next_and_previous_step_favourites(self):
        state = {
            "channel_uuid": "a" * 32,
            "channel": "ARD HD",
            "title": "Tagesschau",
            "art": "",
            "status": "Playing",
            "volume": 0.6,
            "can_switch": True,
            "can_play": False,
            "can_pause": True,
            "can_seek": False,
            "position_us": 0,
            "length_us": 0,
        }
        window = QObject()
        window.media_state = Mock(side_effect=lambda: dict(state))
        window.step_channel = Mock()
        self.bus.registerObject.return_value = True
        self.bus.registerService.return_value = True
        service = MprisService(window)
        adaptor = PlayerAdaptor(service)
        self.assertTrue(adaptor.CanGoNext)
        self.assertTrue(adaptor.CanGoPrevious)
        adaptor.Next()
        adaptor.Previous()
        self.assertEqual([call.args for call in window.step_channel.call_args_list], [(1,), (-1,)])

    def test_mpris_registration_failure_is_nonfatal(self):
        window = QObject()
        window.media_state = Mock()
        self.bus.registerService.return_value = False
        service = MprisService(window)
        self.assertFalse(service.registered)
        service.refresh()
        service.close()
        window.media_state.assert_not_called()
        self.bus.unregisterObject.assert_called_once()
