"""Read-only AppImage resources; never look for Tvheadend on the host PATH."""
import os
from pathlib import Path
import ctypes.util
import importlib
import shutil


def appdir():
    value = os.environ.get("SATIP_APPDIR")
    return Path(value).resolve() if value else None


def backend_binary():
    root = appdir()
    path = root / "usr/bin/tvheadend" if root else None
    return path if path and path.is_file() and not path.is_symlink() else None


def ffmpeg_binary():
    root = appdir()
    if root:
        path = root / "usr/bin/ffmpeg"
        return str(path) if path.is_file() and not path.is_symlink() else None
    return shutil.which("ffmpeg")  # Checkout only; an AppImage never falls back to the host.


def import_mpv():
    root = appdir()
    if root is None:
        return importlib.import_module("mpv")
    library = root / "usr/lib/libmpv.so.2"
    if not library.is_file():
        raise OSError("Bundled libmpv is missing")
    # python-mpv's generic discovery otherwise needs a host linker/ldconfig.
    # Resolve our explicit library only during import; do not replace lookup
    # globally for other native modules or depend on an installed host mpv.
    original = ctypes.util.find_library
    try:
        ctypes.util.find_library = lambda name: str(library) if name == "mpv" else original(name)
        return importlib.import_module("mpv")
    finally:
        ctypes.util.find_library = original


def data_directory():
    value = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    if not value.is_absolute():
        value = Path.home() / ".local/share"
    return value / "satip-desktop"
