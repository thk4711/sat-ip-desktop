"""Qt-independent async time shifting on one owned worker loop."""
import asyncio
import base64
import contextlib
import logging
import sys
import threading
import time

from satip_desktop.core.errors import IPCError
from satip_desktop.core.rolling import RollingBuffer
from satip_desktop.core.timeshift import Timeshift

from .playback import media_tracks
from .resources import ffmpeg_binary
from .timeshift_storage import LocalStorage, StorageUnavailable, ram_directory, remove_runtime

LOG = logging.getLogger(__name__)


class LibmpvAdapter:
    def __init__(self, core, handover):
        self.core = core
        self.handover = handover
        self.closed = False
        self.property_task = None

    async def command(self, *args):
        if self.closed:
            raise IPCError("Player disconnected")
        if args[0] == "set_property":
            args = ("set", *args[1:])
        try:
            async with asyncio.timeout(3):
                return await asyncio.wrap_future(self.core.command_async(*args))
        except TimeoutError:
            self.closed = True
            raise IPCError("Player command timed out", reason="ipc_timeout") from None
        except Exception:
            raise IPCError("Player rejected command") from None

    async def get(self, name):
        if self.closed:
            raise IPCError("Player disconnected")
        try:
            if self.property_task is not None and not self.property_task.done():
                raise IPCError("Player property read still pending")
            # Native property reads are synchronous. At most one is outstanding;
            # timeout closes this adapter rather than accumulating blocked workers.
            self.property_task = asyncio.create_task(
                asyncio.to_thread(getattr, self.core, name.replace("-", "_")))
            self.property_task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
            async with asyncio.timeout(3):
                return await asyncio.shield(self.property_task)
        except TimeoutError:
            self.closed = True
            raise IPCError("Player property timed out", reason="ipc_timeout") from None
        except Exception:
            raise IPCError("Player property unavailable") from None

    def begin_load(self):
        self.handover.set()


class DesktopTimeshift:
    def __init__(self, core, connection, password, budget, prepared, changed, notice, failed,
                 *, storage=None, runtime_factory=ram_directory, buffer_factory=None,
                 audio_languages=None, track_policy=None):
        self.core = core
        self.connection = connection
        self.password = password
        self.audio_languages = tuple(audio_languages) if audio_languages is not None else ("deu",)
        self.track_policy = track_policy
        self.storage = storage or LocalStorage(max_bytes=budget)
        self.prepared, self.changed, self.notice, self.failed = prepared, changed, notice, failed
        self.runtime_factory = runtime_factory
        self.buffer_factory = buffer_factory
        self.handover = threading.Event()
        self.stopping = threading.Event()
        self.loop = None
        self.thread = threading.Thread(target=self.run, name="desktop-timeshift")
        self.thread.start()

    def run(self):
        asyncio.run(self.main())

    async def main(self):
        self.loop = asyncio.get_running_loop()
        self.lock = asyncio.Lock()
        self.queue = asyncio.Queue(maxsize=16)
        self.seek_target = None
        self.seek_queued = False
        self.seek_epoch = 0
        self.playing = False
        self.ipc = LibmpvAdapter(self.core, self.handover)
        self.runtime = None
        self.ts = Timeshift(storage_provider=self.storage, buffer_factory=self.make_buffer)
        monitor = controls = None
        try:
            if self.stopping.is_set():
                return
            path = self.connection.stream_url()
            try:
                if ffmpeg_binary() is None:
                    raise StorageUnavailable("FFmpeg is unavailable; install it for checkout time shifting.")
                self.storage.prepare()
                self.runtime = self.runtime_factory()
                token = base64.b64encode(f"{self.connection.username}:{self.password}".encode()).decode()
                path = await self.ts.prepare(path, "Basic " + token, self.runtime, self.reload)
                if self.ts.buffer:
                    for name, value in self.ts.options().items():
                        await self.ipc.command("set_property", name, value)
            except (OSError, ValueError) as error:
                await self.ts.shutdown()
                reason = str(error) if isinstance(error, StorageUnavailable) else "Cannot prepare local storage or capture."
                self.notice("Time shifting unavailable: " + reason + " Live TV continues.")
            self.password = ""
            if not self.stopping.is_set():
                self.prepared(path if self.ts.buffer else None)
            monitor = asyncio.create_task(self.monitor())
            controls = asyncio.create_task(self.controls())
            while not self.stopping.is_set():
                await asyncio.sleep(.05)
                for task in (monitor, controls):
                    if task.done():
                        await task  # Unexpected worker failure must not silently disable controls.
        except Exception:
            if not self.stopping.is_set():
                self.failed("Time-shift player failed; stop playback and try again.")
        finally:
            for task in (monitor, controls):
                if task:
                    task.cancel()
            await asyncio.gather(*(task for task in (monitor, controls) if task), return_exceptions=True)
            try:
                await self.ts.shutdown()
                if self.runtime is not None:
                    remove_runtime(self.runtime)
            except OSError:
                self.failed("Time-shift cleanup failed; restart the application before removing storage.")
            self.ipc.closed = True
            self.password = ""
            self.loop = None

    def make_buffer(self):
        if self.buffer_factory:
            return self.buffer_factory()
        return RollingBuffer(storage_provider=self.storage, storage_directory=self.storage.directory,
                             process_command=(sys.executable, "-m", "satip_desktop.timeshift_worker",
                                              "--storage", str(self.storage.directory),
                                              "--budget", str(self.storage.max_bytes)))

    def _current_track_policy(self):
        policy = getattr(self, "track_policy", None)
        if callable(policy):
            return policy()
        return {"languages": self.audio_languages, "multichannel": False,
                "include_accessibility": False, "saved_pid": None,
                "subtitle_id": None, "subtitle_pid": None}

    @staticmethod
    def _resolve_subtitle(tracks, policy):
        sub_pid = policy.get("subtitle_pid")
        sub_id = policy.get("subtitle_id")
        if sub_pid is not None:
            for track in tracks or []:
                if (track.get("type") == "sub" and track.get("external") is False
                        and track.get("src-id", track.get("demux-id")) == sub_pid
                        and type(track.get("id")) is int):
                    return track["id"]
        if sub_id is not None:
            for track in tracks or []:
                if track.get("type") == "sub" and track.get("id") == sub_id:
                    return sub_id
        return "no"

    async def reload(self, path, _start, paused):
        self.handover.set()
        try:
            # This is the same programme stream, not a channel change. Select
            # its validated audio BEFORE loading: aid=no would discard early
            # archive audio packets, making the saved pause point unseekable.
            policy = self._current_track_policy()
            initial_tracks = await self.ipc.get("track-list")
            video, audio = media_tracks(
                initial_tracks, policy["languages"],
                multichannel=policy["multichannel"],
                include_accessibility=policy["include_accessibility"],
                saved_pid=policy["saved_pid"],
            )
            sub = self._resolve_subtitle(initial_tracks, policy)
            for name, value in (("pause", True), ("vid", video), ("aid", audio), ("sid", sub),
                                ("cache-secs", 60 if not self.ts.buffer.live_reader else 3)):
                await self.ipc.command("set_property", name, value)
            await self.ipc.command("loadfile", path, "replace")
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    if await self.ipc.get("path") == path:
                        position = await self.ipc.get("time-pos")
                        reloaded_tracks = await self.ipc.get("track-list")
                        policy = self._current_track_policy()
                        video, audio = media_tracks(
                            reloaded_tracks, policy["languages"],
                            multichannel=policy["multichannel"],
                            include_accessibility=policy["include_accessibility"],
                            saved_pid=policy["saved_pid"],
                        )
                        sub = self._resolve_subtitle(reloaded_tracks, policy)
                        if type(position) in (int, float):
                            await self.ipc.command("set_property", "vid", video)
                            await self.ipc.command("set_property", "aid", audio)
                            await self.ipc.command("set_property", "sid", sub)
                            await self.ipc.command("set_property", "pause", paused)
                            return
                except (IPCError, ValueError, TypeError, KeyError):
                    if self.ipc.closed:
                        raise
                await asyncio.sleep(.05)
            raise IPCError("Time-shift reader load timed out", reason="timeshift_reader_timeout")
        finally:
            self.handover.clear()

    def call(self, callback, *args):
        loop = self.loop
        if loop is not None and not self.stopping.is_set():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(callback, *args)

    def started(self):
        self.call(setattr, self, "playing", True)

    def request(self, action, delta=0):
        self.call(self.enqueue, action, delta)

    def enqueue(self, action, delta):
        if not self.playing and action != "recover":
            return
        if action == "seek":
            if not self.ts.active or not self.ts.ranges or self.ts.position is None:
                self.notice("Time shift inactive – press Pause first")
                return
            base = self.ts.position if self.seek_target is None else self.seek_target
            a, b = self.ts.ranges[0][0], self.ts.ranges[-1][1]
            target = max(a, min(b - .5, base + delta))
            if target == base or target == self.seek_target:
                return
            self.seek_target = target
            self.publish(reveal=True)
            if self.seek_queued:
                return
            self.seek_queued = True
        else:
            self.seek_epoch += 1
            self.seek_target = None
        try:
            self.queue.put_nowait(action)
        except asyncio.QueueFull:
            self.seek_queued = False
            self.notice("Time-shift controls are busy; please wait")

    async def controls(self):
        while True:
            action = await self.queue.get()
            async with self.lock:
                try:
                    if not self.ts.buffer and action not in ("live", "recover"):
                        self.notice("Time shifting unavailable; check local storage and restart playback.")
                        continue
                    if action == "seek":
                        target, epoch = self.seek_target, self.seek_epoch
                        if target is not None:
                            await self.ts.action(self.ipc, "skip_forward", target=target)
                        self.seek_queued = False
                        if self.seek_epoch == epoch and self.seek_target != target:
                            if not self.queue.full():
                                self.seek_queued = True
                                self.queue.put_nowait("seek")
                            else:
                                self.seek_target = None
                        elif self.seek_epoch == epoch:
                            self.seek_target = None
                    elif action == "recover":
                        if self.ts.buffer:
                            await self.recover()
                        else:
                            self.failed("TV input interrupted; check the tuner and network, then try again.")
                            self.stopping.set()
                    else:
                        text = await self.ts.action(self.ipc, action)
                        if "unavailable" in text or "Building" in text or "inactive" in text:
                            self.notice(text)
                        self.seek_target = None
                    self.publish(reveal=True)
                except (IPCError, OSError, ValueError) as error:
                    LOG.warning("Time-shift action failed (%s): %s", action,
                                error.reason if isinstance(error, IPCError) else type(error).__name__)
                    if self.ipc.closed:
                        self.failed("Time-shift player is unresponsive; restart the application.")
                        self.stopping.set()
                    elif isinstance(error, IPCError) and error.reason == "timeshift_seek_unavailable":
                        self.seek_target = None
                        self.seek_queued = False
                        self.notice("Building time-shift buffer; wait and retry the seek.")
                        self.publish(reveal=True)
                    else:
                        await self.recover()

    async def monitor(self):
        while True:
            await asyncio.sleep(.5)
            if not self.playing:
                continue
            async with self.lock:
                try:
                    if not self.ts.buffer:
                        continue  # Optional prebuffer failure must not trigger timed retunes.
                    reset = await self.ts.update(self.ipc, 0)
                    if reset:
                        await self.recover()
                    if self.ts.notice:
                        self.notice(self.ts.notice)
                        self.ts.notice = ""
                    self.publish()
                except (IPCError, OSError, ValueError) as error:
                    LOG.warning("Time-shift health failed: %s",
                                error.reason if isinstance(error, IPCError) else type(error).__name__)
                    if self.ipc.closed:
                        self.failed("Time-shift player is unresponsive; restart the application.")
                        self.stopping.set()
                    else:
                        await self.recover()

    async def recover(self):
        if not self.ts.buffer:
            return
        self.handover.set()
        try:
            message = self.ts.notice or "Time-shift capture or storage failed; returning to live TV."
            await self.ts.close()
            self.ts.notice = ""
            await self.ipc.command("set_property", "pause", False)
            # Reopen only after the capture child has released its subscription.
            await self.ipc.command("set_property", "cache-secs", 3)
            self.prepared(None)
            self.playing = False
            self.seek_target = None
            self.notice(message)
            self.publish()
        except (IPCError, OSError, ValueError):
            self.failed("Time-shift recovery failed; restart the application.")
            self.stopping.set()
        finally:
            self.handover.clear()

    def publish(self, reveal=False):
        status = self.ts.status()
        if self.seek_target is not None and self.ts.ranges:
            status["behind_live_seconds"] = max(0, self.ts.ranges[-1][1] - self.seek_target)
        status["reveal"] = reveal
        self.changed(status)

    def stop(self):
        self.stopping.set()

    def join(self):
        self.thread.join()
