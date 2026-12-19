"""Stream-copy FFmpeg capture supervisor, bounded queues and disk copier."""
import asyncio
from collections import deque
from collections.abc import Callable
import contextlib
import csv
import math
import os
from pathlib import Path
import resource
import select
import signal
import socket
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from .state import atomic_json, read_json
from .ts_utils import (
    FEED_BLOCK,
    NAME,
    RAM_SEGMENTS,
    RAW_BYTES,
    SEGMENT_BYTES,
    SESSION,
    capture_notice,
    cleanup,
    first_video_pts,
    ram_storage,
    removed_segments,
    retained,
    retained_ram,
)


class LiveQueue:
    """Single-loop byte-bounded queue; coalesce fragmented network reads."""
    def __init__(self) -> None:
        self.items: deque[bytearray | None] = deque()
        self.bytes: int = 0
        self.available = asyncio.Event()

    def full(self, size: int = 1) -> bool:
        return self.bytes + size > RAW_BYTES

    def qsize(self) -> int:
        return len(self.items)

    def put_nowait(self, data: bytes | bytearray | None) -> None:
        if data is not None:
            if self.full(len(data)):
                raise asyncio.QueueFull
            self.bytes += len(data)
            if self.items and self.items[-1] is not None and len(self.items[-1]) + len(data) <= FEED_BLOCK:
                self.items[-1].extend(data)
            else:
                self.items.append(bytearray(data))
        else:
            self.items.append(None)
        self.available.set()

    def get_nowait(self) -> bytearray | None:
        if not self.items:
            raise asyncio.QueueEmpty
        data = self.items.popleft()
        if data is not None:
            self.bytes -= len(data)
        if not self.items:
            self.available.clear()
        return data

    async def get(self) -> bytearray | None:
        await self.available.wait()
        return self.get_nowait()


class CaptureFeed:
    """Bounded best-effort muxer input; a blocked pipe never blocks live TV."""
    def __init__(self, source: Any) -> None:
        self.source = source
        self.pending: deque[bytearray] = deque()
        self.condition = threading.Condition()
        self.queued_bytes: int = 0
        self.peak_bytes: int = 0
        self.failure: dict[str, Any] = {}
        self.failed = threading.Event()
        self.closed = threading.Event()
        self.last_write: float = time.monotonic()

    def offer(self, data: bytes | bytearray) -> bool:
        if self.failed.is_set() or self.closed.is_set():
            return False
        with self.condition:
            if self.queued_bytes + len(data) > RAW_BYTES:
                # Bound bytes, not read1() calls: tiny network reads must not
                # exhaust a nominally large queue during ordinary bursts.
                self.failure = {"feed_reason": "queue_overflow"}
                self.failed.set()
                return False
            if self.pending and len(self.pending[-1]) + len(data) <= FEED_BLOCK:
                self.pending[-1].extend(data)
            else:
                self.pending.append(bytearray(data))
            self.queued_bytes += len(data)
            self.peak_bytes = max(self.peak_bytes, self.queued_bytes)
            self.condition.notify()
            return True

    def run(self) -> None:
        try:
            while not self.closed.is_set():
                with self.condition:
                    if not self.pending:
                        self.condition.wait(.25)
                        continue
                    data = self.pending.popleft()
                    self.queued_bytes -= len(data)
                self.source.write(data)
                self.source.flush()
                self.last_write = time.monotonic()
        except (OSError, ValueError) as exc:
            self.failure = {"feed_reason": "pipe_write", "feed_exception": type(exc).__name__,
                            "feed_errno": exc.errno if isinstance(exc, OSError) else None}
            self.failed.set()
        finally:
            with contextlib.suppress(OSError, ValueError):
                self.source.close()


def capture(
    directory: Path,
    index: Path,
    parent_fd: int,
    raw_fd: int,
    upstream: str,
    header: str,
    released_fd: int | None = None,
    *,
    ffmpeg: str = "ffmpeg",
    opener: Any = None,
) -> None:
    """Child entry point. Secrets are read on stdin, not exposed in argv."""
    ram_storage(directory)
    if directory.parent != index.parent or not SESSION.fullmatch(directory.name):
        raise OSError("Invalid RAM capture directory")
    config = None
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    # Each individual segment is bounded even if FFmpeg never finds a keyframe.
    resource.setrlimit(resource.RLIMIT_FSIZE, (SEGMENT_BYTES, SEGMENT_BYTES))
    # Feed HTTP ourselves, keeping backend credentials out of child argv.
    process = subprocess.Popen([
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-fflags", "+genpts", "-copyts", "-f", "mpegts", "-probesize", "5242880",
        "-analyzeduration", "5000000", "-i", "pipe:0", "-map", "0:v:0", "-map", "0:a?",
        "-c", "copy", "-f", "segment", "-segment_time", "2",
        "-segment_list", str(directory / "segments.csv"),
        "-segment_list_type", "csv", "-segment_list_size", str(RAM_SEGMENTS),
        "-segment_list_flags", "+live", "-segment_format", "mpegts",
        "-segment_format_options", "mpegts_copyts=1",
        str(directory / "segment-%09d.ts")],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # A bounded HTTP pump thread is deliberately daemonized. Termination closes
    # FFmpeg's stdin; a blocked tuner read cannot keep this process alive.
    feed = CaptureFeed(process.stdin)
    threading.Thread(target=feed.run, daemon=True).start()
    upstream_bytes = 0
    upstream_at = time.monotonic()
    os.set_blocking(raw_fd, False)
    upstream_socket: list[Any] = []
    input_failure: dict[str, Any] = {}

    def pump():
        nonlocal upstream_bytes, upstream_at
        pending = bytearray()
        raw_open = True
        try:
            request = urllib.request.Request(upstream, headers={"Authorization": header.removeprefix("Authorization: ")})
            open_url = opener.open if opener is not None else urllib.request.urlopen
            with open_url(request, timeout=10) as source:
                upstream_socket.append(source.fp.raw._sock)
                while running and process.poll() is None:
                    # read1 forwards the first available bytes; read(n) waits
                    # for a full block and delays sparse initial channel data.
                    data = source.read1(188 * 256)
                    if not data:
                        if running:
                            input_failure["reason"] = "upstream_eof"
                        break
                    upstream_bytes += len(data)
                    upstream_at = time.monotonic()
                    # Deliver original TS before the background muxer. Never
                    # backpressure capture/disk retention on a frozen UI reader.
                    if raw_open:
                        pending.extend(data)
                        try:
                            while pending:
                                count = os.write(raw_fd, pending)
                                del pending[:count]
                        except BlockingIOError:
                            pass
                        except OSError:
                            raw_open = False
                        if not raw_open or len(pending) > 2 * 1024**2:
                            os.close(raw_fd)
                            raw_open = False
                            pending.clear()
                    # Do not let a blocked FFmpeg stdin starve the raw relay.
                    # Overflow fails capture explicitly; it never drops bytes
                    # and silently publishes corrupt time-shift content.
                    feed.offer(data)
        except (OSError, ValueError) as exc:
            if running:
                # urlopen wraps connection timeouts in URLError; read1 may
                # raise TimeoutError directly. Inspect types, never messages.
                cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                input_failure.update(reason="upstream_timeout" if isinstance(cause, TimeoutError) else "upstream_error",
                    exception=type(exc).__name__, errno=cause.errno if isinstance(cause, OSError) else None)
        finally:
            if raw_open:
                os.close(raw_fd)
            feed.closed.set()

    pump_thread = threading.Thread(target=pump, daemon=True)
    pump_thread.start()
    items: list[dict[str, Any]] = []
    last_end = -math.inf
    last_segment = time.monotonic()
    error = ""
    published: tuple[str, ...] | None = None
    health_published = 0.0
    reason = ""
    stage = "ram_storage"
    failure: dict[str, Any] = {}

    def health():
        now = time.monotonic()
        return {"upstream_bytes": upstream_bytes, "upstream_age": round(now - upstream_at, 3),
                "capture_write_age": round(now - feed.last_write, 3),
                "capture_queue_chunks": len(feed.pending),
                "capture_queue_bytes": feed.queued_bytes, "capture_queue_peak_bytes": feed.peak_bytes}

    try:
        while running:
            if select.select([parent_fd], [], [], .25)[0] and not os.read(parent_fd, 1):
                break
            stage = "ram_storage"
            ram_storage(directory)
            stage = "segment_index"
            rows = []
            try:
                with (directory / "segments.csv").open() as source:
                    rows = list(csv.reader(source))[-RAM_SEGMENTS:]
            except FileNotFoundError:
                pass
            known = {s["name"] for s in items}
            for row in rows:
                if len(row) != 3:
                    continue  # May observe an unfinished CSV line.
                name = Path(row[0]).name
                if not NAME.fullmatch(name) or name in known:
                    continue
                try:
                    start, end = float(row[1]), float(row[2])
                    if name == "segment-000000000.ts":
                        start = first_video_pts(directory / name, end)
                    if not math.isfinite(start + end) or end <= start or end <= last_end:
                        continue
                    size = (directory / name).stat().st_size
                except (ValueError, FileNotFoundError):
                    continue
                items.append({"name": name, "start": start, "end": end, "bytes": size})
                known.add(name)
                last_end = end
                last_segment = time.monotonic()
            stage = "ram_retention"
            keep = retained_ram(items)
            names = {s["name"] for s in keep}
            for item in items:
                if item["name"] not in names:
                    (directory / item["name"]).unlink(missing_ok=True)
            items = keep
            # Unlinked files held by a slow client are accounted by statvfs;
            # the HTTP side closes each descriptor before waiting on a socket.
            now = time.monotonic()
            stage = "capture_health"
            if input_failure:
                reason = input_failure["reason"]
                raise OSError("Upstream interrupted")
            if process.poll() is not None:
                reason = "muxer_exit"
                raise OSError("Muxer exited")
            if feed.failed.is_set():
                reason = "capture_blocked"
                raise OSError("Capture input blocked")
            if now - last_segment > 15:
                reason = "upstream_stalled" if now - upstream_at > 10 else "segment_stalled"
                raise OSError("Capture stopped")
            signature = tuple(s["name"] for s in items)
            if signature != published or now - health_published >= 1:
                stage = "publish"
                atomic_json(index, {"segments": items, "config": config, "error": "",
                    "health": health()}, 0o600, durable=False)
                published = signature
                health_published = now
    except (OSError, ValueError) as exc:
        error = capture_notice(reason)
        failure = {"reason": reason or stage, "stage": stage,
                   "exception": input_failure.get("exception", type(exc).__name__),
                   "errno": input_failure.get("errno", exc.errno if isinstance(exc, OSError) else None),
                   "muxer_returncode": process.poll(), "segments": len(items),
                   "segment_age": round(time.monotonic() - last_segment, 3),
                   "health": health(), **feed.failure}
        # Never retain exception text, stream URLs, credentials or FFmpeg stderr.
        atomic_json(index.parent / "last-capture-failure.json", failure, 0o600, durable=False)
        # Publish the cause before potentially slow FFmpeg/socket teardown.
        atomic_json(index, {"segments": items, "config": config, "error": error,
                            "health": failure["health"], "failure": failure}, 0o600, durable=False)
    finally:
        running = False
        feed.closed.set()
        if released_fd is not None:
            # A connection setup may not have supplied a socket yet. Never
            # acknowledge release while its pump can still open a subscription.
            for upstream_sock in upstream_socket:
                with contextlib.suppress(OSError):
                    upstream_sock.shutdown(socket.SHUT_RDWR)
            pump_thread.join(.5)
            if not pump_thread.is_alive():
                os.write(released_fd, b"R")
            os.close(released_fd)
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        process.wait()
        atomic_json(index, {"segments": items, "config": config, "error": error,
                            "health": failure.get("health", health()), "failure": failure}, 0o600, durable=False)
        os.close(parent_fd)


def copy_disk(
    directory: Path,
    ram_directory: Path,
    ram_index: Path,
    index: Path,
    parent_fd: int,
    position: float,
    *,
    storage_provider: Callable[[], dict[str, Any] | None] | None = None,
    storage_directory: Path | None = None,
) -> None:
    """Independent on-demand copier; slow disk I/O cannot block RAM retention.

    No backend subscription and no FFmpeg restart. Only completed RAM segments
    are copied. The parent lifetime pipe stops this writer on Return to live.
    """
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    resource.setrlimit(resource.RLIMIT_FSIZE, (SEGMENT_BYTES, SEGMENT_BYTES))

    def alive(timeout=0):
        nonlocal running
        if select.select([parent_fd], [], [], timeout)[0] and not os.read(parent_fd, 1):
            running = False
        return running

    items: list[dict[str, Any]] = []
    config: dict[str, Any] | None = None
    error = ""
    ready = False
    owned = False
    last_end = -1.0
    stage = "activation"
    failure: dict[str, Any] = {}
    published: tuple[tuple[str, ...], dict[str, Any], bool] | None = None
    ram_stamp: int | None = None
    ram_seen = time.monotonic()
    try:
        config = storage_provider() if storage_provider is not None else None
        if (not config or storage_directory is None or directory.parent != storage_directory
                or not SESSION.fullmatch(directory.name)
                or not SESSION.fullmatch(ram_directory.name) or ram_directory.parent != ram_index.parent
                or type(position) not in (int, float) or not math.isfinite(position)):
            raise OSError("Local time-shift activation unavailable")
        ram_storage(ram_directory)
        for old in storage_directory.iterdir():
            if SESSION.fullmatch(old.name) and old.is_dir() and not old.is_symlink():
                cleanup(old)
        directory.mkdir(mode=0o700)
        owned = True
        atomic_json(directory / "owner.json", {"pid": os.getpid()}, 0o600, durable=False)
        assert storage_provider is not None
        while alive(.25):
            stage = "storage"
            current = storage_provider()
            if not current or current["uuid"] != config["uuid"] or current["device"] != config["device"]:
                raise OSError("Local storage unavailable")
            config = current
            stage = "ram_index"
            stamp = ram_index.stat().st_mtime_ns
            if stamp != ram_stamp:
                ram_stamp = stamp
                ram_seen = time.monotonic()
            if time.monotonic() - ram_seen > 15:
                raise OSError("RAM capture stalled")
            data = read_json(ram_index)
            segments = data.get("segments", [])
            if data.get("error") or not segments:
                raise OSError("RAM capture unavailable")
            if not ready and not segments[0]["start"] <= position <= segments[-1]["end"]:
                raise OSError("Paused position no longer retained in RAM")
            for item in segments:
                if item["end"] <= last_end:
                    continue
                name = item["name"]
                if not NAME.fullmatch(name) or not 0 < item["bytes"] <= SEGMENT_BYTES:
                    raise OSError("Invalid RAM segment")
                temporary = directory / (name + ".part")
                stage = "ram_segment"
                try:
                    source_fd = os.open(ram_directory / name, os.O_RDONLY | os.O_NOFOLLOW)
                except FileNotFoundError:
                    # An activation snapshot can contain expired history older
                    # than the requested pause point. It is not needed. Never
                    # skip a missing segment after capture has started, or one
                    # containing the pause point: that would hide a real gap.
                    if not ready and last_end < 0 and item["end"] < position:
                        continue
                    raise
                try:
                    stage = "disk_write"
                    dest_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    try:
                        copied = 0
                        while alive():
                            chunk = os.read(source_fd, 64 * 1024)
                            if not chunk:
                                break
                            offset = 0
                            while offset < len(chunk) and alive():
                                written = os.write(dest_fd, chunk[offset:])
                                if written <= 0:
                                    raise OSError("Local disk write failed")
                                offset += written
                            copied += offset
                    finally:
                        os.close(dest_fd)
                finally:
                    os.close(source_fd)
                if not running:
                    break
                if copied != item["bytes"]:
                    raise OSError("Incomplete local disk segment")
                stage = "disk_publish"
                os.replace(temporary, directory / name)
                items.append(dict(item))
                last_end = item["end"]
                space = os.statvfs(directory)
                keep = retained(items, config["max_bytes"], config["minutes"], space.f_bavail * space.f_frsize)
                removed = removed_segments(items, keep)
                items = keep
                ready = any(s["start"] <= position <= s["end"] for s in items) if not ready else True
                # Publish readiness promptly, then batch later additions below.
                if published is None and ready:
                    atomic_json(index, {"segments": items, "config": config, "ready": ready, "error": ""}, 0o600, durable=False)
                    published = (tuple(s["name"] for s in items), dict(config), ready)
                for evicted in removed:
                    (directory / evicted["name"]).unlink(missing_ok=True)
            # Apply a changed budget even when no new segment completed.
            space = os.statvfs(directory)
            keep = retained(items, config["max_bytes"], config["minutes"], space.f_bavail * space.f_frsize)
            removed = removed_segments(items, keep)
            items = keep
            signature = (tuple(s["name"] for s in items), dict(config), ready)
            if signature != published:
                atomic_json(index, {"segments": items, "config": config, "ready": ready, "error": ""}, 0o600, durable=False)
                published = signature
            for evicted in removed:
                (directory / evicted["name"]).unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if running:
            error = ("Time-shift capture fell behind – returning to live TV"
                     if stage in ("ram_index", "ram_segment") else
                     "Local time-shift storage unavailable – returning to live TV"
                     if stage == "storage" else
                     "Local time-shift storage error – returning to live TV")
            failure = {"stage": stage, "exception": type(exc).__name__,
                       "errno": exc.errno if isinstance(exc, OSError) else None,
                       "last_end": last_end, "segments": len(items),
                       "ram_age": round(time.monotonic() - ram_seen, 3)}
            # Keep one bounded, credential-free record across session cleanup.
            atomic_json(index.parent / "last-disk-failure.json", failure, 0o600, durable=False)
    finally:
        # Cleanup happens here, not on the controller's event loop. A blocked
        # disk syscall must not prevent the independent RAM writer from trimming.
        atomic_json(index, {"segments": [], "config": config, "ready": False, "error": error,
                            "failure": failure}, 0o600, durable=False)
        if owned and directory.exists() and not directory.is_symlink():
            # Our own pid is still live; remove only this process's known files.
            for path in directory.iterdir():
                if (NAME.fullmatch(path.name.removesuffix(".part")) or path.name == "owner.json") and not path.is_symlink():
                    if path.is_file() and path.stat().st_uid == os.getuid():
                        path.unlink(missing_ok=True)
            try:
                directory.rmdir()
            except OSError:
                pass
        os.close(parent_fd)
