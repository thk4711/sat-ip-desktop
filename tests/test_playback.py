from concurrent.futures import Future
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from satip_desktop.config import Connection
from satip_desktop.playback import media_tracks


def tracks(codec="h264", language="deu"):
    return [{"type": "video", "id": 1, "codec": codec, "demux-w": 1920, "demux-h": 1080},
            {"type": "audio", "id": 2, "codec": "mp2", "lang": language,
             "visual-impaired": False, "hearing-impaired": False, "external": False,
             "src-id": 301, "demux-channel-count": 2}]


class MediaPolicyTests(unittest.TestCase):
    def test_h264_and_mpeg2_normal_german_audio(self):
        for codec in ("h264", "mpeg2video"):
            self.assertEqual(media_tracks(tracks(codec)), (1, 2))

    def test_unsupported_video_and_missing_audio_fail_closed(self):
        for items in (tracks("hevc"), [], tracks()[:1]):
            with self.assertRaises(ValueError):
                media_tracks(items)
        items = tracks()
        items[0]["demux-w"] = 3840
        with self.assertRaises(ValueError):
            media_tracks(items)

    def test_accessibility_is_rejected_and_ties_use_lowest_pid(self):
        items = tracks()
        items[1]["hearing-impaired"] = True
        with self.assertRaises(ValueError):
            media_tracks(items)
        items = tracks()
        items.append({**items[1], "id": 3, "src-id": 302})
        self.assertEqual(media_tracks(list(reversed(items))), (1, 2))

    def test_language_preference_aliases_and_fallback(self):
        items = tracks(language="ger")
        items.append({**items[1], "id": 3, "src-id": 302, "lang": "en"})
        self.assertEqual(media_tracks(items, ["eng", "deu"]), (1, 3))
        self.assertEqual(media_tracks(items, ["deu", "eng"]), (1, 2))
        self.assertEqual(media_tracks(items, ["fra"]), (1, 2))
        self.assertEqual(media_tracks(tracks(language=None)), (1, 2))
        self.assertEqual(media_tracks(tracks(language="eng")), (1, 2))


def _qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _FakeCore:
    demuxer_cache_duration = 1.5

    def __init__(self, track_reader):
        self.commands = []
        self._track_reader = track_reader

    @property
    def track_list(self):
        return self._track_reader()

    def command_async(self, *args):
        self.commands.append(args)
        future = Future()
        future.set_result(None)
        return future

    def terminate(self):
        pass


class TrackLifecycleTests(unittest.TestCase):
    def setUp(self):
        from satip_desktop.player import Player
        self.app = _qt_app()
        self.player = Player()
        self.player.finite_stream = True

    def tearDown(self):
        self.player.shutdown()
        self.player.shutdown_thread.join(timeout=2)
        self.assertFalse(self.player.shutdown_thread.is_alive())
        self.app.processEvents()

    def test_overlapping_loaded_events_for_same_load_do_not_overwrite_track_thread(self):
        entered, release = threading.Event(), threading.Event()
        reads = []

        def read_tracks():
            reads.append(threading.get_ident())
            entered.set()
            release.wait(2)
            return tracks()

        self.player.core = _FakeCore(read_tracks)
        self.player.play(Connection(channel_uuid="a" * 32), "private")
        try:
            self.player._handle_event("loaded", 0)
            self.assertTrue(entered.wait(1))
            first = self.player.track_thread
            self.player._handle_event("loaded", 0)
            self.assertIs(self.player.track_thread, first)
            self.assertEqual(len(reads), 1)
            self.assertFalse(self.player.track_timer.isActive())
            release.set()
            first.join(timeout=2)
            for _ in range(4):
                self.app.processEvents()
            self.assertEqual(self.player.state, "playing")
            self.assertEqual(len(reads), 1)
        finally:
            release.set()

    def test_overlapping_loaded_after_channel_switch_waits_without_overwriting(self):
        entered, release = threading.Event(), threading.Event()
        reads = []

        def read_tracks():
            reads.append(len(reads) + 1)
            if len(reads) == 1:
                entered.set()
                release.wait(2)
            return tracks()

        self.player.core = _FakeCore(read_tracks)
        self.player.play(Connection(channel_uuid="a" * 32), "private")
        try:
            self.player._handle_event("loaded", 0)
            self.assertTrue(entered.wait(1))
            first = self.player.track_thread
            self.player.stop()
            self.app.processEvents()
            self.player.play(Connection(channel_uuid="b" * 32), "private")
            self.player._handle_event("loaded", 0)
            self.assertIs(self.player.track_thread, first)
            self.assertTrue(self.player.tracks_pending)
            self.assertTrue(self.player.track_timer.isActive())
            self.assertEqual(len(reads), 1)
            release.set()
            first.join(timeout=2)
            self.app.processEvents()
            self.assertEqual(self.player.state, "loading")
            self.player._read_tracks()
            second = self.player.track_thread
            self.assertIsNot(second, first)
            second.join(timeout=2)
            for _ in range(4):
                self.app.processEvents()
            self.assertEqual(len(reads), 2)
            self.assertEqual(self.player.state, "playing")
        finally:
            release.set()


class ShutdownBoundsTests(unittest.TestCase):
    def test_main_uses_bounded_worker_joins_and_still_closes_backend(self):
        from satip_desktop.__main__ import SHUTDOWN_JOIN_TIMEOUT, main
        guide_worker = Mock(is_alive=Mock(return_value=True))
        backend_worker = Mock(is_alive=Mock(return_value=True))
        with (patch.object(sys, "argv", ["satip-desktop"]),
              patch("PySide6.QtWidgets.QApplication", return_value=Mock(exec=Mock(return_value=0))),
              patch("satip_desktop.__main__.load_preferences", return_value=Mock()),
              patch("satip_desktop.gui.Window") as window_cls,
              patch("satip_desktop.resources.backend_binary", return_value=Path("/fake/tvheadend")),
              patch("satip_desktop.resources.data_directory", return_value=Path("/tmp/fake-satip-data")),
              patch("satip_desktop.resources.appdir", return_value=None),
              patch("satip_desktop.local_backend.LocalBackend") as backend_cls,
              patch("satip_desktop.desktop_entry.configure_application"),
              patch("satip_desktop.appearance.apply_appearance")):
            window = window_cls.return_value
            window.guide.worker = guide_worker
            window.backend_worker = backend_worker
            self.assertEqual(main(), 0)
            window.guide.close.assert_called_once()
            guide_worker.join.assert_called_once_with(timeout=SHUTDOWN_JOIN_TIMEOUT)
            backend_worker.join.assert_called_once_with(timeout=SHUTDOWN_JOIN_TIMEOUT)
            self.assertGreater(SHUTDOWN_JOIN_TIMEOUT, 0)
            backend_cls.return_value.close.assert_called_once()

    def test_programme_guide_worker_is_daemon(self):
        from satip_desktop.epg import ProgrammeGuide
        app = _qt_app()
        entered, release = threading.Event(), threading.Event()
        backend = Mock()
        backend.directory = None
        backend.api.side_effect = lambda: (entered.set(), release.wait(2), Mock(request=Mock(return_value={})))[-1]
        guide = ProgrammeGuide()
        try:
            guide.select(backend, "ch1")
            self.assertTrue(entered.wait(1))
            self.assertIsNotNone(guide.worker)
            self.assertTrue(guide.worker.daemon)
        finally:
            release.set()
            guide.close()
            if guide.worker is not None:
                guide.worker.join(timeout=2)
            app.processEvents()

    def test_backend_restore_worker_is_daemon(self):
        from satip_desktop.config import Preferences
        from satip_desktop.gui import Window
        app = _qt_app()
        entered, release = threading.Event(), threading.Event()
        window = Window(Preferences(), Path("/tmp/unused-preferences.json"), preferences_writable=False)
        window.local_backend = Mock(directory=Path("/tmp/unused-backend"))
        try:
            with patch("satip_desktop.receiver.Receiver") as receiver_cls, \
                 patch("satip_desktop.resources.appdir", return_value=Path("/tmp/unused-appdir")):
                receiver = receiver_cls.return_value
                receiver.selection.return_value = {"url": "http://192.168.1.20:38400/description.xml"}
                receiver.connect.side_effect = lambda *_args, **_kwargs: (
                    entered.set(), release.wait(2), {"tuners": {}})[-1]
                window.restore_receiver()
                self.assertTrue(entered.wait(1))
                self.assertIsNotNone(window.backend_worker)
                self.assertTrue(window.backend_worker.daemon)
        finally:
            release.set()
            if window.backend_worker is not None:
                window.backend_worker.join(timeout=2)
            window.video.shutdown()
            window.player.shutdown()
            window.player.shutdown_thread.join(timeout=2)
            window.close()
            app.processEvents()
