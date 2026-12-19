"""MPEG-TS timestamp parsing, segment retention windows and tmpfs checks."""
import os
from pathlib import Path
import re
from typing import Any

from .state import read_json
from .timeshift import RESERVE

SEGMENT_BYTES = 32 * 1024**2
MAX_SEGMENTS = 4096
RAM_BYTES = 64 * 1024**2
RAM_SECONDS = 20
RAM_RESERVE = 64 * 1024**2
RAM_SEGMENTS = 32
RAW_BYTES = 6 * 1024**2
FEED_BLOCK = 64 * 1024
RAW_SECONDS = 2
PTS_WRAP = 2**33 / 90000
NAME = re.compile(r"segment-[0-9]{9}\.ts")
SESSION = re.compile(r"rolling-[0-9a-f]{32}")


def capture_notice(reason: str) -> str:
    if reason in ("upstream_eof", "upstream_timeout", "upstream_error", "upstream_stalled"):
        return "TV input interrupted – returning to live TV"
    if reason == "capture_blocked":
        return "Time-shift capture input blocked – returning to live TV"
    if reason in ("muxer_exit", "segment_stalled"):
        return "Time-shift capture stopped – returning to live TV"
    return "Time-shift prebuffer unavailable – returning to live TV"


def cleanup(directory: Path) -> None:
    """Remove only our flat, owned session files; never follow links."""
    if (not SESSION.fullmatch(directory.name) or directory.is_symlink()
            or directory.stat().st_uid != os.getuid()):
        return
    if (directory / "owner.json").is_symlink():
        return
    try:
        owner = read_json(directory / "owner.json")
        command = (Path("/proc") / str(owner["pid"]) / "cmdline").read_bytes().split(b"\0")
        if b"satip_desktop.core.rolling" in command and str(directory).encode() in command:
            return  # A different live capture (including a validation probe).
        if b"satip_desktop.timeshift_worker" in command and str(directory).encode() in command:
            return  # Another desktop instance owns this local session.
    except (OSError, ValueError, KeyError, TypeError):
        pass
    for path in directory.iterdir():
        if (NAME.fullmatch(path.name.removesuffix(".part")) or path.name in ("segments.csv", "owner.json")) and not path.is_symlink():
            if path.is_file() and path.stat().st_uid == os.getuid():
                path.unlink(missing_ok=True)
    try:
        directory.rmdir()
    except OSError:
        pass


def process_start(pid: int) -> str:
    # comm may contain spaces/parentheses; field 22 follows the final ")".
    return (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]


def retained(segments: list[dict[str, Any]], budget: int, minutes: int, free: int) -> list[dict[str, Any]]:
    """Whole-segment window. Leave room for the in-progress bounded file."""
    items = list(segments)
    total = sum(s["bytes"] for s in items)
    while len(items) > 1 and (total + SEGMENT_BYTES > budget
            or free < RESERVE + SEGMENT_BYTES
            or len(items) > MAX_SEGMENTS
            or (minutes and items[-1]["end"] - items[0]["start"] > minutes * 60)):
        old = items.pop(0)
        total -= old["bytes"]
        free += old["bytes"]
    if total + SEGMENT_BYTES > budget or free < RESERVE + SEGMENT_BYTES:
        raise OSError("Insufficient local buffer space")
    return items


def removed_segments(segments: list[dict[str, Any]], keep: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Find evictions in linear time, including when nothing was removed."""
    names = {item["name"] for item in keep}
    return [item for item in segments if item["name"] not in names]


def ram_storage(directory: Path) -> None:
    """Require real tmpfs; never fall back to disk."""
    directory = directory.absolute()
    if any(p.is_symlink() for p in (directory, *directory.parents)):
        raise OSError("Linked RAM directory refused")
    directory = directory.resolve(strict=True)
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        mount = Path(fields[4])
        if directory == mount or mount in directory.parents:
            mounts.append((len(mount.parts), fields[fields.index("-") + 1]))
    if not mounts or max(mounts)[1] != "tmpfs":
        raise OSError("Time-shift prebuffer requires tmpfs")
    space = os.statvfs(directory)
    if space.f_bavail * space.f_frsize < RAM_RESERVE:
        raise OSError("Insufficient RAM prebuffer space")


def retained_ram(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = list(segments)
    total = sum(s["bytes"] for s in items)
    while len(items) > 1 and (total + SEGMENT_BYTES > RAM_BYTES
            or len(items) > RAM_SEGMENTS or items[-1]["end"] - items[0]["start"] > RAM_SECONDS):
        total -= items.pop(0)["bytes"]
    if total + SEGMENT_BYTES > RAM_BYTES:
        raise OSError("RAM segment exceeded the prebuffer budget")
    return items


def first_video_pts(path: Path, near: float) -> float:
    """Recover the first list entry's real PTS (FFmpeg lists it as zero)."""
    with path.open("rb") as source:
        while data := source.read(188 * 256):
            for start in range(0, len(data) - 187, 188):
                packet = data[start:start + 188]
                if packet[0] != 0x47 or not packet[1] & 0x40:
                    continue
                control = (packet[3] >> 4) & 3
                if control not in (1, 3):
                    continue
                offset = 4 + (1 + packet[4] if control == 3 else 0)
                p = packet[offset:]
                if len(p) < 14 or p[:3] != b"\x00\x00\x01" or not 0xe0 <= p[3] <= 0xef or not p[7] & 0x80:
                    continue
                q = p[9:14]
                pts = (((q[0] >> 1) & 7) << 30) | (q[1] << 22) | ((q[2] >> 1) << 15) | (q[3] << 7) | (q[4] >> 1)
                value = pts / 90000
                return value + round((near - value) / PTS_WRAP) * PTS_WRAP
    raise OSError("No video timestamp in the first RAM segment")
