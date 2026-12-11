"""Selected-stream startup buffering, cancellation and bounded native reads."""
from concurrent.futures import Future
import threading
import unittest

from PySide6.QtWidgets import QApplication

from satip_desktop.config import Connection
from satip_desktop.player import Player
from test_playback import tracks


APP = QApplication.instance() or QApplication([])


class Core:
    demuxer_cache_duration = 1.5

    def __init__(self):
        self.commands = []

    def command_async(self, *args):
        self.commands.append(args)
        future = Future()
        future.set_result(None)
        return future

    def terminate(self):
        pass


class StartupBufferTests(unittest.TestCase):
    def setUp(self):
        self.player = Player()
        self.core = self.player.core = Core()
        self.player.play(Connection(channel_uuid="a" * 32), "private")

    def tearDown(self):
        self.player.shutdown()
        self.player.shutdown_thread.join(timeout=2)
        self.assertFalse(self.player.shutdown_thread.is_alive())
        APP.processEvents()

    def selected(self):
        self.player._handle_tracks(self.player.generation, tracks())
        return self.player.generation, self.player.startup_epoch

    def test_audio_is_selected_before_background_cache_read_and_unpause(self):
        self.core.demuxer_cache_duration = .2
        self.selected()
        self.assertIn(("set", "aid", 2), self.core.commands)
        self.assertNotIn(("set", "pause", False), self.core.commands)
        APP.processEvents()  # Commands completed: now read selected-stream cache.
        self.player.cache_thread.join(timeout=2)
        APP.processEvents()
        self.assertEqual(self.player.state, "loading")
        self.assertTrue(self.player.timeout.isActive())
        self.assertTrue(self.player.cache_timer.isActive())
        self.core.demuxer_cache_duration = 1
        self.player._check_startup_cache()
        self.player.cache_thread.join(timeout=2)
        for _ in range(3):
            APP.processEvents()
        self.assertEqual(self.player.state, "playing")
        self.assertEqual(self.core.commands.count(("set", "pause", False)), 1)
        self.assertFalse(self.player.timeout.isActive())
        self.assertFalse(self.player.cache_timer.isActive())

    def test_missing_invalid_or_insufficient_cache_keeps_picture_paused(self):
        generation, epoch = self.selected()
        for value in (None, False, True, "1", float("nan"), float("inf"), -1, 0, .99):
            with self.subTest(value=value):
                self.player._handle_startup_cache(generation, epoch, value, False)
                self.assertTrue(self.player.startup_pending)
                self.assertNotIn(("set", "pause", False), self.core.commands)

    def test_cache_is_not_read_until_audio_selection_command_completes(self):
        pending = Future()
        class DelayedCore(Core):
            def command_async(self, *args):
                if args == ("set", "aid", 2):
                    self.commands.append(args)
                    return pending
                return super().command_async(*args)
        self.player.core = DelayedCore()
        self.selected()
        APP.processEvents()
        self.assertIsNone(self.player.cache_thread)
        pending.set_result(None)
        APP.processEvents()
        self.assertIsNotNone(self.player.cache_thread)

    def test_shutdown_discards_ready_reply_and_cancels_polling(self):
        generation, epoch = self.selected()
        self.player.shutdown()
        self.player.shutdown_thread.join(timeout=2)
        self.player._handle_startup_cache(generation, epoch, 3, False)
        self.assertFalse(self.player.startup_pending)
        self.assertFalse(self.player.cache_timer.isActive())
        self.assertNotIn(("set", "pause", False), self.core.commands)

    def test_stop_and_new_channel_ignore_old_cache_result(self):
        generation, epoch = self.selected()
        self.player.stop()
        APP.processEvents()
        self.player.play(Connection(channel_uuid="b" * 32), "private")
        self.selected()
        self.player._handle_startup_cache(generation, epoch, 3, False)
        self.assertNotIn(("set", "pause", False), self.core.commands)
        self.assertTrue(self.player.startup_pending)

    def test_same_channel_reader_replacement_ignores_old_cache_result(self):
        generation, epoch = self.selected()
        self.player._load_stream(None)
        self.selected()
        self.player._handle_startup_cache(generation, epoch, 3, False)
        self.assertNotIn(("set", "pause", False), self.core.commands)

    def test_existing_tune_deadline_cancels_buffer_wait(self):
        generation, epoch = self.selected()
        self.player.timeout.timeout.emit()
        self.assertFalse(self.player.startup_pending)
        self.assertFalse(self.player.cache_timer.isActive())
        self.player._handle_startup_cache(generation, epoch, 3, False)
        self.assertNotIn(("set", "pause", False), self.core.commands)

    def test_finite_demo_does_not_wait_for_a_second_of_history(self):
        self.player.finite_stream = True
        self.selected()
        APP.processEvents()
        self.assertEqual(self.player.state, "playing")
        self.assertFalse(self.player.startup_pending)
        self.assertIsNone(self.player.cache_thread)

    def test_native_read_failure_stops_without_unpausing(self):
        generation, epoch = self.selected()
        errors = []
        self.player.error.connect(errors.append)
        self.player._handle_startup_cache(generation, epoch, None, True)
        self.assertFalse(self.player.startup_pending)
        self.assertTrue(errors)
        self.assertNotIn(("set", "pause", False), self.core.commands)

    def test_blocked_property_read_is_off_gui_thread_and_never_accumulates(self):
        entered, release = threading.Event(), threading.Event()
        reader_threads = []
        class BlockingCore(Core):
            @property
            def demuxer_cache_duration(self):
                reader_threads.append(threading.get_ident())
                entered.set()
                release.wait(2)
                return 1.5
        self.player.core = BlockingCore()
        self.selected()
        try:
            APP.processEvents()
            self.assertTrue(entered.wait(1))
            worker = self.player.cache_thread
            self.player._check_startup_cache()
            self.player._load_stream(None)
            self.selected()
            APP.processEvents()
            self.player._check_startup_cache()
            self.assertIs(self.player.cache_thread, worker)
            self.assertEqual(len(reader_threads), 1)
            self.assertNotEqual(reader_threads[0], threading.get_ident())
            self.player.stop()
            release.set()
            worker.join(timeout=2)
            APP.processEvents()
            self.assertNotIn(("set", "pause", False), self.player.core.commands)
        finally:
            release.set()
