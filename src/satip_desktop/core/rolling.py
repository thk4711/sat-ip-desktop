"""Private loopback HTTP live-relay and rolling-archive playback server.

Capture and retention live in sibling modules (capture and ts_utils);
the capture supervisor runs in a separate process so retention continues if
the UI freezes, and a parent pipe closes it if the controller dies.
"""
import asyncio
from collections import deque
import json
import logging
import math
import os
from pathlib import Path
import secrets
from collections.abc import Callable
import socket
import sys
import time
from typing import Any

from .capture import CaptureFeed, LiveQueue, capture, copy_disk
from .state import atomic_json, read_json
from .ts_utils import (
    FEED_BLOCK,
    MAX_SEGMENTS,
    NAME,
    PTS_WRAP,
    RAM_BYTES,
    RAM_RESERVE,
    RAM_SECONDS,
    RAM_SEGMENTS,
    RAW_BYTES,
    RAW_SECONDS,
    RESERVE,
    SEGMENT_BYTES,
    SESSION,
    capture_notice,
    cleanup,
    first_video_pts,
    process_start,
    ram_storage,
    removed_segments,
    retained,
    retained_ram,
)

__all__ = [
    "CaptureFeed",
    "FEED_BLOCK",
    "LiveQueue",
    "MAX_SEGMENTS",
    "NAME",
    "PTS_WRAP",
    "RAM_BYTES",
    "RAM_RESERVE",
    "RAM_SECONDS",
    "RAM_SEGMENTS",
    "RAW_BYTES",
    "RAW_SECONDS",
    "RESERVE",
    "RollingBuffer",
    "SEGMENT_BYTES",
    "SESSION",
    "capture",
    "capture_notice",
    "cleanup",
    "copy_disk",
    "first_video_pts",
    "process_start",
    "ram_storage",
    "removed_segments",
    "retained",
    "retained_ram",
]

LOG = logging.getLogger(__name__)


class RollingBuffer:
    def __init__(
        self,
        worker: Any = None,
        *,
        storage_provider: Callable[[], dict[str, Any] | None] | None = None,
        storage_directory: Path | None = None,
        process_command: tuple[str, ...] | None = None,
    ) -> None:
        self.storage_provider = storage_provider
        self.storage_directory = storage_directory
        self.process_command = process_command or (sys.executable, "-m", "satip_desktop.core.rolling")
        self.worker = worker
        self.process: Any = None
        self.parent_fd: int | None = None
        self.server: asyncio.Server | None = None
        self.clients: set[asyncio.StreamWriter] = set()
        self.tasks: set[asyncio.Task[Any]] = set()
        self.directory: Path | None = None
        self.index: Path | None = None
        self.segments: list[dict[str, Any]] = []
        self.segment_by_name: dict[str, dict[str, Any]] = {}
        self.timeline_sources: tuple[list[dict[str, Any]], list[dict[str, Any]] | None] | None = None
        self.archive_read: asyncio.Task[tuple[bytes | None, OSError | None]] | None = None
        self.archive_reads: int = 0
        self.archive_read_seconds: float = 0.0
        self.archive_read_max: float = 0.0
        self.config: dict[str, Any] | None = None
        self.error: str = ""
        self.origin: float = 0.0
        self.path: str | None = None
        self.token: str = secrets.token_hex(16)
        self.index_stamp: int | None = None
        self.capture_health: dict[str, Any] = {}
        self.capture_health_at: float | None = None
        self.capture_failure: dict[str, Any] = {}
        self.raw_at: float | None = None
        self.raw_received: int = 0
        self.live_sent: int = 0
        self.live_sent_at: float | None = None
        self.ram_segments: list[dict[str, Any]] = []
        self.disk_segments: list[dict[str, Any]] = []
        self.disk_process: asyncio.subprocess.Process | None = None
        self.disk_parent_fd: int | None = None
        self.disk_directory: Path | None = None
        self.disk_index: Path | None = None
        self.disk_stamp: int | None = None
        self.disk_enabled: bool = False
        self.disk_ready: bool = False
        self.disk_error: str = ""
        self.disk_failure: dict[str, Any] = {}
        self.raw_reader: asyncio.StreamReader | None = None
        self.raw_writer: asyncio.StreamWriter | None = None
        self.raw_task: asyncio.Task[None] | None = None
        self.raw_preroll: deque[tuple[float, bytes]] = deque()
        self.raw_bytes: int = 0
        self.raw_error: str = ""
        self.live_clients: dict[asyncio.StreamWriter, LiveQueue] = {}
        self.live_paused: bool = False
        self.live_reader: bool = False
        self.raw_overflow: bool = False
        self.anchor: float | None = None
        self.position_offset: float | None = None
        self.closing: bool = False
        self.close_task: asyncio.Task[None] | None = None

    def refresh(self):
        try:
            stamp = self.index.stat().st_mtime_ns if self.index else None
            if stamp != self.index_stamp:
                data = read_json(self.index) if self.index else {}
                self.index_stamp = stamp
                segments = data.get("segments", [])
                if segments != self.ram_segments:
                    self.ram_segments = segments
                self.error = data.get("error", "")
                self.capture_health = data.get("health", {})
                self.capture_health_at = time.monotonic()
                self.capture_failure = data.get("failure", {})
        except FileNotFoundError:
            if self.ram_segments:
                self.ram_segments = []
            self.index_stamp = None
        if self.process and self.process.returncode is not None:
            self.error = self.error or "Time-shift prebuffer unavailable – returning to live TV"
        if self.disk_enabled and self.disk_index is not None:
            try:
                stamp = self.disk_index.stat().st_mtime_ns
                if stamp != self.disk_stamp:
                    data = read_json(self.disk_index)
                    self.disk_stamp = stamp
                    segments = data.get("segments", [])
                    if segments != self.disk_segments:
                        self.disk_segments = segments
                    self.disk_ready = data.get("ready") is True
                    self.disk_error = data.get("error", "")
                    self.disk_failure = data.get("failure", {})
                    self.config = data.get("config") or self.config
            except FileNotFoundError:
                pass
            if self.disk_process and self.disk_process.returncode is not None:
                self.disk_error = self.disk_error or "Local time-shift storage error – returning to live TV"
        sources = (self.ram_segments, self.disk_segments if self.disk_enabled else None)
        if self.timeline_sources is not None and all(
                current is previous for current, previous in zip(sources, self.timeline_sources, strict=True)):
            return
        self.timeline_sources = sources
        items = {s["name"]: {**s, "location": "ram"} for s in self.ram_segments}
        if self.disk_enabled:
            items.update({s["name"]: {**s, "location": "disk"} for s in self.disk_segments})
        self.segments = sorted(items.values(), key=lambda s: s["start"])
        self.segment_by_name = items

    async def feed_raw(self) -> None:
        assert self.raw_reader is not None
        try:
            while data := await self.raw_reader.read(64 * 1024):
                now = time.monotonic()
                self.raw_at = now
                self.raw_received += len(data)
                self.raw_preroll.append((now, data))
                self.raw_bytes += len(data)
                while self.raw_preroll and (self.raw_bytes > RAW_BYTES or now - self.raw_preroll[0][0] > RAW_SECONDS):
                    self.raw_bytes -= len(self.raw_preroll.popleft()[1])
                for writer, queue in list(self.live_clients.items()):
                    if queue.full(len(data)):
                        if not self.raw_overflow:
                            if self.live_paused:
                                LOG.debug("Live TV relay reader queue overflow while paused")
                            else:
                                LOG.warning("Live TV relay reader queue overflow (paused=False)")
                        self.raw_overflow = True
                        if not self.live_paused:
                            writer.transport.abort()
                        continue
                    queue.put_nowait(data)
            if not self.closing:
                self.raw_error = "Live TV relay unavailable"
        except OSError:
            if not self.closing:
                self.raw_error = "Live TV relay unavailable"
        finally:
            for queue in self.live_clients.values():
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait(None)

    def diagnostics(self):
        now = time.monotonic()
        health = {"relay_worker_pid": self.worker.process.pid if self.worker and self.worker.process else None,
                  "relay_capture_pid": self.process.pid if self.process else None,
                  "relay_bytes": self.raw_received,
                  "relay_age": round(now - self.raw_at, 3) if self.raw_at is not None else None,
                  "relay_overflow": self.raw_overflow,
                  "relay_queue_chunks": max((q.qsize() for q in self.live_clients.values()), default=0)}
        health.update(relay_queue_bytes=max((q.bytes for q in self.live_clients.values()), default=0),
                      relay_clients=len(self.live_clients), relay_sent_bytes=self.live_sent,
                      relay_send_age=round(now - self.live_sent_at, 3) if self.live_sent_at is not None else None)
        health.update(archive_reads=self.archive_reads,
                      archive_read_seconds=round(self.archive_read_seconds, 3),
                      archive_read_max_seconds=round(self.archive_read_max, 3),
                      archive_read_pending=self.archive_read is not None)
        # Only fixed numeric fields, never paths, authentication or raw metadata.
        for name in ("upstream_bytes", "upstream_age", "capture_write_age", "capture_queue_chunks",
                     "capture_queue_bytes", "capture_queue_peak_bytes"):
            value = self.capture_health.get(name)
            health[name] = (value if isinstance(value, (int, float)) and not isinstance(value, bool)
                            and math.isfinite(value) else None)
        return health

    async def serve_live(self, writer):
        queue = LiveQueue()
        initial = [data for _, data in self.raw_preroll]
        self.live_clients[writer] = queue
        try:
            for chunk in initial:
                writer.write(chunk)
                await writer.drain()
                self.live_sent += len(chunk)
                self.live_sent_at = time.monotonic()
            while not self.raw_error:
                data = await queue.get()
                if data is None:
                    break
                writer.write(data)
                await writer.drain()
                self.live_sent += len(data)
                self.live_sent_at = time.monotonic()
        finally:
            self.live_clients.pop(writer, None)

    def live(self):
        if self.raw_error:
            raise OSError("Live relay unavailable")
        self.refresh()
        self.anchor = self.ram_segments[-1]["end"] if self.ram_segments else None
        self.position_offset = None
        self.origin = 0
        self.live_reader = True
        self.live_paused = False
        self.raw_overflow = False
        assert self.server is not None
        port = self.server.sockets[0].getsockname()[1]
        self.path = f"http://127.0.0.1:{port}/{self.token}/live.ts"
        return self.path

    def calibrate(self, position):
        # Both paths preserve broadcast PTS. Correct only MPEG-TS wrap epochs;
        # do not add the segment start to mpv's absolute time-pos.
        if self.position_offset is None:
            anchor = self.anchor
            if anchor is None and self.ram_segments:
                anchor = self.ram_segments[-1]["end"]
            if anchor is not None:
                offset = round((anchor - position) / PTS_WRAP) * PTS_WRAP
                # mpv can briefly report zero during reader replacement. It
                # is not a PTS wrap: even after epoch correction it is nowhere
                # near the segment we opened. Wait for a real decoder position.
                if abs(anchor - position - offset) > 60:
                    return False
                self.position_offset = offset
                self.origin = self.position_offset
        return True

    async def activate(self, position):
        if self.disk_enabled and self.disk_ready:
            return
        if self.disk_process:
            await self.deactivate()
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            self.refresh()
            if self.error:
                raise OSError("RAM capture unavailable")
            if self.ram_segments and self.ram_segments[0]["start"] <= position <= self.ram_segments[-1]["end"]:
                break
            if self.ram_segments and position < self.ram_segments[0]["start"]:
                raise OSError("Pause position is outside the RAM prebuffer")
            await asyncio.sleep(.05)
        else:
            raise OSError("Building RAM prebuffer timed out")
        if self.storage_directory is None or self.index is None or self.directory is None:
            raise OSError("Local time-shift storage directory is not configured")
        token = secrets.token_hex(16)
        self.disk_directory = self.storage_directory / ("rolling-" + token)
        self.disk_index = self.index.parent / ("disk-" + token + ".json")
        self.disk_stamp = None
        self.disk_error = ""
        self.disk_ready = False
        self.disk_segments = []
        read_fd, self.disk_parent_fd = os.pipe()
        try:
            self.disk_process = await asyncio.create_subprocess_exec(
                *self.process_command, "--disk",
                str(self.disk_directory), str(self.directory), str(self.index),
                str(self.disk_index), str(read_fd), pass_fds=(read_fd,),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            self.disk_enabled = True
            assert self.disk_process.stdin is not None
            self.disk_process.stdin.write(json.dumps(position).encode())
            await self.disk_process.stdin.drain()
            self.disk_process.stdin.close()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                self.refresh()
                if self.disk_error:
                    raise OSError("Local capture unavailable")
                if self.disk_ready:
                    return
                await asyncio.sleep(.05)
            raise OSError("Local time-shift activation timed out")
        except BaseException:
            await self.deactivate()
            raise
        finally:
            os.close(read_fd)

    async def deactivate(self):
        self.disk_enabled = False
        self.disk_ready = False
        if self.disk_parent_fd is not None:
            os.close(self.disk_parent_fd)
            self.disk_parent_fd = None
        if self.disk_process:
            try:
                await asyncio.wait_for(self.disk_process.wait(), 3)
            except TimeoutError:
                if self.disk_process.returncode is None:
                    self.disk_process.kill()
                try:
                    await asyncio.wait_for(self.disk_process.wait(), 2)
                except TimeoutError:
                    raise OSError("Local disk writer has not stopped; storage is not safe to remove") from None
            self.disk_process = None
        if self.disk_index:
            self.disk_index.unlink(missing_ok=True)
            self.disk_index = None
        self.disk_segments = []
        self.disk_error = ""
        self.refresh()

    def read_segment(self, item: dict[str, Any], directories: tuple[Path, ...] | list[Path] | None = None) -> bytes:
        if directories is None:
            search_dirs: list[Path] = []
            if self.disk_enabled and self.disk_directory is not None:
                search_dirs.append(self.disk_directory)
            if self.directory is not None:
                search_dirs.append(self.directory)
            directories = search_dirs
        for directory in directories:
            try:
                return (directory / item["name"]).read_bytes()
            except FileNotFoundError:
                continue
        raise FileNotFoundError("Retained segment expired")

    async def read_archive(self, item: dict[str, Any]) -> bytes:
        # Cancelling a socket cannot cancel a running filesystem read. Keep its
        # task owned until completion; a replacement reader waits rather than
        # accumulating workers/buffers during rapid cache-miss seeks.
        while self.archive_read is not None:
            await asyncio.shield(self.archive_read)
        search_dirs: list[Path] = []
        if self.disk_enabled and self.disk_directory is not None:
            search_dirs.append(self.disk_directory)
        if self.directory is not None:
            search_dirs.append(self.directory)
        started = time.monotonic()
        directories = tuple(search_dirs)

        def read():
            try:
                return self.read_segment(item, directories), None
            except OSError as error:
                # Carry expected expiry/I/O errors as data. Python 3.14 logs
                # exceptions in shielded tasks after their waiter is cancelled,
                # even when another owner explicitly retrieves that exception.
                return None, error

        task = asyncio.create_task(asyncio.to_thread(read))
        self.archive_read = task

        def finished(done):
            elapsed = time.monotonic() - started
            self.archive_reads += 1
            self.archive_read_seconds += elapsed
            self.archive_read_max = max(self.archive_read_max, elapsed)
            if self.archive_read is done:
                self.archive_read = None
            # Retrieve errors even if the owning socket was cancelled.
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        data, error = await asyncio.shield(task)
        if error is not None:
            raise error
        assert data is not None
        return data

    async def start(self, upstream, header, runtime):
        self.config = self.storage_provider() if self.storage_provider is not None else None
        if not self.config:
            return False
        ram_storage(runtime)
        for directory in runtime.iterdir():
            if SESSION.fullmatch(directory.name) and directory.is_dir() and not directory.is_symlink():
                cleanup(directory)
        for index in runtime.glob("rolling-*.json"):
            if (SESSION.fullmatch(index.stem) and not index.is_symlink()
                    and index.stat().st_uid == os.getuid()
                    and not (runtime / index.stem).exists()):
                index.unlink(missing_ok=True)
        self.directory = runtime / ("rolling-" + self.token)
        self.directory.mkdir(mode=0o700)
        self.index = runtime / ("rolling-" + self.token + ".json")
        read_fd, self.parent_fd = os.pipe()
        read_socket, write_socket = socket.socketpair()
        raw_fd = write_socket.detach()
        self.raw_reader, self.raw_writer = await asyncio.open_connection(sock=read_socket, limit=128 * 1024)
        self.raw_task = asyncio.create_task(self.feed_raw())
        os.set_inheritable(read_fd, True)
        try:
            # No tuner URL or credentials in argv/logs/status.
            if self.worker:
                self.process = await self.worker.spawn(self.directory, self.index,
                    upstream, header, read_fd, raw_fd)
                owner = {"pid": self.process.pid, "start_ticks": process_start(self.process.pid)}
            else:
                self.process = await asyncio.create_subprocess_exec(
                    *self.process_command, str(self.directory),
                    str(self.index), str(read_fd), str(raw_fd), pass_fds=(read_fd, raw_fd),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL)
                owner = {"pid": self.process.pid}
                assert self.process.stdin is not None
                self.process.stdin.write(json.dumps([upstream, header]).encode())
                await self.process.stdin.drain()
                self.process.stdin.close()
            atomic_json(self.directory / "owner.json", owner, 0o600, durable=False)
        finally:
            os.close(read_fd)
            os.close(raw_fd)
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0, limit=8192)
        # Raw live data does not wait for FFmpeg probing or segment completion.
        return True

    def playback(self, target=None):
        self.refresh()
        if not self.segments:
            raise OSError("No retained content")
        target = self.segments[-1]["start"] if target is None else max(self.segments[0]["start"], min(target, self.segments[-1]["end"] - .1))
        # Broadcast segment timestamps can have small gaps. Start at the
        # preceding segment, never jump to the newest file for a gap target.
        segment = next((s for s in reversed(self.segments) if s["start"] <= target), self.segments[0])
        self.anchor = segment["start"]
        self.position_offset = None
        self.origin = 0
        self.live_reader = False
        assert self.server is not None
        port = self.server.sockets[0].getsockname()[1]
        self.path = f"http://127.0.0.1:{port}/{self.token}/{segment['name']}"
        return self.path, max(0, target - segment["start"])

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self.tasks.add(task)
        self.clients.add(writer)
        try:
            async with asyncio.timeout(3):
                request = await reader.readline()
                while await reader.readline() not in (b"\r\n", b"\n", b""):
                    pass
            parts = request.decode("ascii").split()
            prefix = "/" + self.token + "/"
            if (len(parts) != 3 or parts[0] != "GET" or not parts[1].startswith(prefix)
                    or (parts[1][len(prefix):] != "live.ts" and not NAME.fullmatch(parts[1][len(prefix):])) or len(self.clients) > 2):
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            name = parts[1][len(prefix):]
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n")
            await writer.drain()
            if name == "live.ts":
                await self.serve_live(writer)
                return
            sequence = int(name[8:17])
            while self.process and self.process.returncode is None:
                self.refresh()
                if self.error:
                    break
                item = self.segment_by_name.get(f"segment-{sequence:09d}.ts")
                if item:
                    # Never retain an open unlinked segment over socket waits.
                    data = await self.read_archive(item)
                    for offset in range(0, len(data), 64 * 1024):
                        writer.write(data[offset:offset + 64 * 1024])
                        # A paused player may intentionally stop reading for
                        # hours. Keep this bounded segment in RAM, never on an
                        # open disk descriptor; close() cancels the socket task.
                        await writer.drain()
                    sequence += 1
                elif self.segments and sequence < int(self.segments[0]["name"][8:17]):
                    break  # Controller will explicitly clamp an expired viewer.
                else:
                    await asyncio.sleep(.1)
        except (OSError, ValueError, TimeoutError, asyncio.LimitOverrunError):
            pass
        finally:
            # A paused socket can contain pending writes. Do not wait forever
            # for those bytes to drain when a seek/shutdown cancels the reader.
            writer.transport.abort()
            self.clients.discard(writer)
            if task is not None:
                self.tasks.discard(task)
            try:
                async with asyncio.timeout(1):
                    await writer.wait_closed()
            except (OSError, TimeoutError):
                pass

    async def disconnect(self):
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        if self.worker:
            from .lifecycle import complete
            # A blocked archive read can outlive the bounded close attempt.
            # Retry failed cleanup once it finishes, while sharing successful
            # or still-running cleanup across repeated callers.
            if (self.close_task is None or self.close_task.done()
                    and not self.close_task.cancelled() and self.close_task.exception() is not None):
                self.close_task = asyncio.create_task(self._close())
            await complete(self.close_task)
        else:
            await self._close()

    async def _close(self):
        LOG.debug("Stopping rolling capture")
        self.closing = True
        await self.deactivate()
        server, self.server = self.server, None
        if server:
            server.close()
        # Python 3.13+ wait_closed() also waits for active client transports.
        # Cancel/abort those first, otherwise channel changes deadlock here.
        await self.disconnect()
        if self.archive_read is not None:
            try:
                async with asyncio.timeout(2):
                    await asyncio.shield(self.archive_read)
            except TimeoutError:
                raise OSError("Archive read has not stopped; storage is not safe to remove") from None
        if server:
            await server.wait_closed()
        LOG.debug("Rolling readers closed")
        if self.raw_task:
            self.raw_task.cancel()
            await asyncio.gather(self.raw_task, return_exceptions=True)
            self.raw_task = None
        if self.raw_writer:
            self.raw_writer.transport.abort()
            self.raw_writer = None
        if self.parent_fd is not None:
            os.close(self.parent_fd)
            self.parent_fd = None
        if self.process and self.worker:
            await self.process.release()
            LOG.debug("Rolling upstream released; retiring capture generation")
            self.worker.retire(self.process, self.directory, self.index)
            self.process = None
            return
        if self.process:
            try:
                await asyncio.wait_for(self.process.wait(), 5)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
            self.process = None
        LOG.info("Time-shift buffer closed")
        if self.directory and self.directory.exists():
            cleanup(self.directory)
        if self.index:
            self.index.unlink(missing_ok=True)


if __name__ == "__main__":
    if sys.argv[1] == "--disk":
        position = json.loads(sys.stdin.buffer.read())
        copy_disk(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]),
                  Path(sys.argv[5]), int(sys.argv[6]), position)
    else:
        upstream, header = json.loads(sys.stdin.buffer.read())
        capture(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), upstream, header)
