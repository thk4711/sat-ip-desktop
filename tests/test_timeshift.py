"""Isolated desktop storage, async adapter and rolling-buffer control tests."""
import asyncio
from concurrent.futures import Future
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from satip_desktop.core.errors import IPCError
from satip_desktop.core.rolling import RollingBuffer, retained, RESERVE, SEGMENT_BYTES
from satip_desktop.core.timeshift import Timeshift
from satip_desktop.config import Preferences
from satip_desktop.resources import ffmpeg_binary
from satip_desktop.timeshift import DesktopTimeshift, LibmpvAdapter
from satip_desktop.timeshift_storage import LocalStorage, cache_directory, ram_directory, cleanup_runtime
from satip_desktop.core.state import atomic_json
from test_playback import tracks


class StorageTests(unittest.TestCase):
    def test_existing_group_writable_cache_parent_is_preserved_and_history_is_private(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / "satip-desktop"
            parent.mkdir(mode=0o775)
            parent.chmod(0o775)  # Match the real pre-existing desktop cache, independent of umask.
            unrelated = parent / "existing-cache"
            unrelated.write_text("keep")
            storage = LocalStorage(parent / "timeshift")
            storage.prepare()
            self.assertIsNotNone(storage())
            self.assertEqual(parent.stat().st_mode & 0o777, 0o775)
            self.assertEqual(storage.directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(unrelated.read_text(), "keep")

    def test_stale_runtime_cleanup_preserves_live_and_unfamiliar_files(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "satip-desktop-abcdefgh"
            directory.mkdir(mode=0o700)
            marker = directory / "desktop-owner.json"
            atomic_json(marker, {"pid": 123, "start_ticks": "old"}, durable=False)
            index = directory / ("rolling-" + "a" * 32 + ".json")
            index.write_text("{}")
            with patch("satip_desktop.timeshift_storage.process_start", return_value="old"):
                cleanup_runtime(directory)
                self.assertTrue(index.exists())
            unknown = directory / "user-file"
            unknown.write_text("keep")
            with patch("satip_desktop.timeshift_storage.process_start", side_effect=FileNotFoundError):
                cleanup_runtime(directory)
            self.assertEqual(unknown.read_text(), "keep")
            self.assertFalse(index.exists())
            # A marked, otherwise empty dead runtime can be removed completely.
            unknown.unlink()
            atomic_json(marker, {"pid": 123, "start_ticks": "old"}, durable=False)
            with patch("satip_desktop.timeshift_storage.process_start", side_effect=FileNotFoundError):
                cleanup_runtime(directory)
            self.assertFalse(directory.exists())

    def test_local_storage_is_private_without_usb_readiness_and_does_not_write_media(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "history"
            storage = LocalStorage(root)
            storage.prepare()
            config = storage()
            self.assertTrue(config["uuid"].startswith("local-"))
            self.assertEqual(config["directory"], str(root))
            self.assertEqual(config["max_bytes"], 4 * 1024**3)
            self.assertEqual(config["minutes"], 0)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(root.iterdir()), [])

    def test_rejects_linked_nonprivate_and_replaced_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / "history"
            storage = LocalStorage(directory)
            storage.prepare()
            directory.rename(root / "previous")
            directory.mkdir(mode=0o700)
            self.assertIsNone(storage())
            directory.rmdir()
            directory.symlink_to(root / "previous", target_is_directory=True)
            self.assertIsNone(storage())
            with self.assertRaises(OSError):
                storage.prepare()
            directory.unlink()
            directory.mkdir(mode=0o755)
            with self.assertRaises(OSError):
                storage.prepare()

    def test_disk_space_and_write_failures_disable_capture(self):
        with tempfile.TemporaryDirectory() as temp:
            storage = LocalStorage(Path(temp) / "history")
            storage.prepare()
            with patch("satip_desktop.timeshift_storage.os.statvfs",
                       return_value=SimpleNamespace(f_bavail=1024, f_frsize=4096)):
                self.assertIsNone(storage())
            with patch("satip_desktop.timeshift_storage.tempfile.mkstemp", side_effect=OSError):
                self.assertIsNone(storage())

    def test_cache_path_uses_xdg_and_ignores_relative_base(self):
        with patch.dict(os.environ, {"XDG_CACHE_HOME": "/example/cache"}):
            self.assertEqual(cache_directory(), Path("/example/cache/satip-desktop/timeshift"))
        with patch.dict(os.environ, {"XDG_CACHE_HOME": "relative"}):
            self.assertEqual(cache_directory(), Path.home() / ".cache/satip-desktop/timeshift")

    def test_ram_failure_never_falls_back_to_disk(self):
        with patch("satip_desktop.timeshift_storage.ram_storage", side_effect=OSError), \
                patch("satip_desktop.timeshift_storage.tempfile.mkdtemp") as create:
            with self.assertRaises(OSError):
                ram_directory()
            create.assert_not_called()

    def test_bundle_ffmpeg_does_not_use_host_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("satip_desktop.resources.appdir", return_value=root), \
                    patch("satip_desktop.resources.shutil.which") as host:
                self.assertIsNone(ffmpeg_binary())
                binary = root / "usr/bin/ffmpeg"
                binary.parent.mkdir(parents=True)
                binary.touch()
                self.assertEqual(ffmpeg_binary(), str(binary))
                host.assert_not_called()

    def test_preferences_validate_time_shift_limits(self):
        for values in ({"timeshift_gib": True}, {"timeshift_gib": 0}, {"timeshift_gib": 65},
                       {"timeshift_enabled": 1}):
            with self.assertRaises(ValueError):
                replace(Preferences(), **values).validate()

    def test_rolling_retention_keeps_a_bounded_window(self):
        segments = [{"name": f"segment-{i:09d}.ts", "bytes": SEGMENT_BYTES,
                     "start": i * 2, "end": i * 2 + 2} for i in range(40)]
        window = retained(segments, 5 * SEGMENT_BYTES, 0, RESERVE + 50 * SEGMENT_BYTES)
        self.assertEqual(window, segments[-4:])


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_ended_direct_fallback_fails_instead_of_leaving_a_hidden_capture(self):
        engine = DesktopTimeshift.__new__(DesktopTimeshift)
        engine.ts = SimpleNamespace(buffer=None)
        engine.playing = False
        engine.seek_epoch = 0
        engine.seek_target = None
        engine.seek_queued = False
        engine.queue = asyncio.Queue()
        engine.lock = asyncio.Lock()
        engine.stopping = threading.Event()
        engine.failed = Mock()
        engine.publish = Mock()
        engine.enqueue("recover", 0)
        task = asyncio.create_task(engine.controls())
        await asyncio.sleep(0)
        self.assertTrue(engine.stopping.is_set())
        engine.failed.assert_called_once()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_archive_audio_is_selected_before_loading_to_preserve_seek_cache(self):
        engine = DesktopTimeshift.__new__(DesktopTimeshift)
        engine.handover = threading.Event()
        engine.audio_languages = ("eng", "deu")
        engine.ts = SimpleNamespace(buffer=SimpleNamespace(live_reader=False))
        multilingual = tracks()
        multilingual.append({**multilingual[1], "id": 3, "src-id": 302, "lang": "eng"})
        values = {"track-list": multilingual, "path": "http://127.0.0.1/archive", "time-pos": 100}
        engine.ipc = SimpleNamespace(closed=False, command=AsyncMock(),
                                     get=AsyncMock(side_effect=lambda name: values[name]))
        await engine.reload(values["path"], 0, True)
        commands = [call.args for call in engine.ipc.command.await_args_list]
        load = next(i for i, command in enumerate(commands) if command[0] == "loadfile")
        self.assertIn(("set_property", "aid", 3), commands[:load])
        self.assertIn(("set_property", "aid", 3), commands[load + 1:])
        self.assertNotIn(("set_property", "aid", "no"), commands)
        self.assertEqual(commands[-1], ("set_property", "pause", True))
        self.assertFalse(engine.handover.is_set())

    async def test_reload_preserves_runtime_selected_audio_pid_and_subtitle(self):
        engine = DesktopTimeshift.__new__(DesktopTimeshift)
        engine.handover = threading.Event()
        engine.audio_languages = ("deu",)
        engine.track_policy = lambda: {
            "languages": ("deu",), "multichannel": False, "include_accessibility": False,
            "saved_pid": 302, "subtitle_id": 5, "subtitle_pid": 401,
        }
        engine.ts = SimpleNamespace(buffer=SimpleNamespace(live_reader=False))
        multilingual = tracks()
        multilingual.append({**multilingual[1], "id": 3, "src-id": 302, "lang": "eng"})
        multilingual.append({"type": "sub", "id": 5, "codec": "dvb_subtitle", "lang": "deu",
                             "external": False, "src-id": 401})
        values = {"track-list": multilingual, "path": "http://127.0.0.1/archive", "time-pos": 50}
        engine.ipc = SimpleNamespace(closed=False, command=AsyncMock(),
                                     get=AsyncMock(side_effect=lambda name: values[name]))
        await engine.reload(values["path"], 0, False)
        commands = [call.args for call in engine.ipc.command.await_args_list]
        self.assertIn(("set_property", "aid", 3), commands)
        self.assertIn(("set_property", "sid", 5), commands)

    async def test_commands_and_properties_use_libmpv_without_ipc_socket(self):
        core = Mock()
        future = Future()
        future.set_result(None)
        core.command_async.return_value = future
        core.time_pos = 123.5
        handover = threading.Event()
        adapter = LibmpvAdapter(core, handover)
        await adapter.command("set_property", "pause", True)
        core.command_async.assert_called_with("set", "pause", True)
        self.assertEqual(await adapter.get("time-pos"), 123.5)
        adapter.begin_load()
        self.assertTrue(handover.is_set())

    async def test_command_error_is_sanitized(self):
        core = Mock()
        future = Future()
        future.set_exception(ValueError("private credentials"))
        core.command_async.return_value = future
        adapter = LibmpvAdapter(core, threading.Event())
        with self.assertRaises(IPCError) as caught:
            await adapter.command("seek", 1, "absolute+exact")
        self.assertNotIn("private", str(caught.exception))

    async def test_injected_buffer_factory_does_not_load_pi_experiments(self):
        config = {"uuid": "local", "device": "1", "boot_id": "boot"}
        buffer = Mock()
        buffer.config = config
        buffer.start = AsyncMock(return_value=True)
        buffer.close = AsyncMock()
        buffer.live.return_value = "http://127.0.0.1/private/live.ts"
        ts = Timeshift(storage_provider=lambda: config, buffer_factory=lambda: buffer)
        with patch("satip_desktop.core.rolling.RollingBuffer", side_effect=AssertionError):
            path = await ts.prepare("upstream", "secret", Path("/unused"), AsyncMock())
        self.assertEqual(path, buffer.live.return_value)
        await ts.shutdown()
        buffer.close.assert_awaited_once()

    async def test_rapid_seeks_accumulate_one_pending_target_and_clamp(self):
        engine = DesktopTimeshift.__new__(DesktopTimeshift)
        engine.playing = True
        engine.ts = SimpleNamespace(active=True, ranges=[(10, 200)], position=100)
        engine.queue = asyncio.Queue(maxsize=16)
        engine.seek_target = None
        engine.seek_queued = False
        engine.seek_epoch = 0
        engine.publish = Mock()
        engine.notice = Mock()
        for _ in range(5):
            engine.enqueue("seek", 10)
        self.assertEqual(engine.seek_target, 150)
        self.assertEqual(engine.queue.qsize(), 1)
        engine.enqueue("seek", -30)
        self.assertEqual(engine.seek_target, 120)
        engine.enqueue("seek", 1000)
        self.assertEqual(engine.seek_target, 199.5)
        engine.enqueue("live", 0)
        self.assertIsNone(engine.seek_target)
        self.assertEqual(engine.seek_epoch, 1)

    async def test_buffer_uses_exec_worker_and_explicit_local_storage(self):
        engine = DesktopTimeshift.__new__(DesktopTimeshift)
        engine.buffer_factory = None
        engine.storage = SimpleNamespace(directory=Path("/private/history"), max_bytes=1024**3)
        buffer = engine.make_buffer()
        self.assertIsInstance(buffer, RollingBuffer)
        self.assertIs(buffer.storage_provider, engine.storage)
        self.assertIn("satip_desktop.timeshift_worker", buffer.process_command)
        self.assertNotIn("fork", buffer.process_command)
        self.assertEqual(buffer.storage_directory, engine.storage.directory)

    async def test_failure_notices_use_local_storage_wording_directly(self):
        ts = Timeshift(storage_provider=lambda: None)
        ipc = SimpleNamespace(closed=False, command=AsyncMock(), get=AsyncMock())
        text = await ts.action(ipc, "pause")
        self.assertNotIn("USB", text)
        self.assertIn("local storage", text)
        ts_no_provider = Timeshift()
        self.assertIsNone(ts_no_provider.storage())
