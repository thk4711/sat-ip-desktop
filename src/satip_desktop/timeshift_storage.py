"""Private local disk history and verified tmpfs prebuffer, never appliance mounts."""
import os
from pathlib import Path
import re
import tempfile

from satip_desktop.core.rolling import (RAM_BYTES, RAM_RESERVE, RESERVE, SEGMENT_BYTES, SESSION,
                                      cleanup, process_start, ram_storage)
from satip_desktop.core.state import atomic_json, boot_id, read_json

RUNTIME = re.compile(r"satip-desktop-[a-z0-9_]{8}")
INDEX = re.compile(r"(?:rolling|disk|usb)-[0-9a-f]{32}\.json")


class StorageUnavailable(OSError):
    """A fixed, user-facing storage reason, without private paths or exception text."""


def cache_parent(path):
    path = Path(path).absolute()
    if any(item.is_symlink() for item in (path, *path.parents)):
        raise StorageUnavailable("The time-shift storage path contains a symbolic link.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise StorageUnavailable("The application cache folder belongs to another user.")
    return path


def cache_directory():
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    if not base.is_absolute():
        base = Path.home() / ".cache"
    return base / "satip-desktop/timeshift"


def private_directory(path):
    path = Path(path).absolute()
    if any(item.is_symlink() for item in (path, *path.parents)):
        raise StorageUnavailable("The time-shift history folder contains a symbolic link.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise StorageUnavailable("The time-shift history folder must be owned by you with permissions 0700.")
    return path


class LocalStorage:
    def __init__(self, directory=None, max_bytes=4 * 1024**3):
        self.directory = Path(directory) if directory is not None else cache_directory()
        if (not self.directory.is_absolute() or type(max_bytes) is not int
                or not 1024**3 <= max_bytes <= 64 * 1024**3):
            raise ValueError("Invalid local time-shift storage configuration")
        self.max_bytes = max_bytes
        self.identity = None

    def prepare(self):
        # A pre-existing application cache parent need not itself be private.
        # Keep its permissions unchanged; only our dedicated history is 0700.
        cache_parent(self.directory.parent)
        private_directory(self.directory)
        info = self.directory.stat()
        self.identity = (info.st_dev, info.st_ino)
        if self() is None:
            raise StorageUnavailable("Time-shift storage is not writable or has less than 1 GiB free space.")

    def __call__(self):
        try:
            if any(item.is_symlink() for item in (self.directory, *self.directory.parents)):
                return None
            info = self.directory.stat()
            if (info.st_uid != os.getuid() or info.st_mode & 0o077
                    or self.identity != (info.st_dev, info.st_ino)):
                return None
            space = os.statvfs(self.directory)
            if space.f_bavail * space.f_frsize < RESERVE + SEGMENT_BYTES:
                return None
            # Opening a file checks ACL/read-only failures too, without writing media.
            fd, name = tempfile.mkstemp(prefix=".writable-", dir=self.directory)
            os.close(fd)
            os.unlink(name)
            return {"version": 1, "boot_id": boot_id(), "directory": str(self.directory),
                    "uuid": f"local-{info.st_dev}-{info.st_ino}",
                    "device": str(info.st_dev), "minutes": 0, "max_bytes": self.max_bytes}
        except (OSError, ValueError):
            return None


def ram_directory():
    candidates = [os.environ.get("XDG_RUNTIME_DIR"), "/dev/shm"]
    for value in candidates:
        if not value or not Path(value).is_absolute():
            continue
        directory = None
        try:
            ram_storage(Path(value))
            for old in Path(value).glob("satip-desktop-*"):
                cleanup_runtime(old)
            space = os.statvfs(value)
            if space.f_bavail * space.f_frsize < RAM_RESERVE + RAM_BYTES:
                continue
            directory = Path(tempfile.mkdtemp(prefix="satip-desktop-", dir=value))
            ram_storage(directory)
            atomic_json(directory / "desktop-owner.json",
                        {"pid": os.getpid(), "start_ticks": process_start(os.getpid())}, durable=False)
            return directory
        except OSError:
            if directory is not None:
                directory.rmdir()
    raise StorageUnavailable("Time shifting needs writable RAM storage with at least 128 MiB free.")


def remove_runtime(directory):
    # Only bounded metadata remains after RollingBuffer has stopped its owned children.
    for path in directory.iterdir():
        if path.name in ("last-disk-failure.json", "last-usb-failure.json", "last-capture-failure.json", "desktop-owner.json") and not path.is_symlink():
            path.unlink()
    directory.rmdir()


def cleanup_runtime(directory):
    """Reclaim only marked, owned, dead desktop runtimes, without following links."""
    try:
        if not RUNTIME.fullmatch(directory.name) or directory.is_symlink():
            return
        info = directory.stat()
        marker = directory / "desktop-owner.json"
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or marker.is_symlink():
            return
        owner = read_json(marker)
        try:
            if process_start(owner["pid"]) == owner["start_ticks"]:
                return
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            pass
        for path in directory.iterdir():
            if SESSION.fullmatch(path.name) and path.is_dir() and not path.is_symlink():
                cleanup(path)
        # A still-retiring child or unfamiliar directory keeps its metadata.
        if any(path.is_dir() for path in directory.iterdir()):
            return
        for path in directory.iterdir():
            if INDEX.fullmatch(path.name) and not path.is_symlink() and path.stat().st_uid == os.getuid():
                path.unlink()
        remove_runtime(directory)
    except (OSError, ValueError, KeyError, TypeError):
        pass  # Unknown data is never a licence for recursive deletion.
