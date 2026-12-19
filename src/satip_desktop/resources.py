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


def is_flatpak():
    return bool(os.environ.get("FLATPAK_ID"))


def ffmpeg_binary():
    root = appdir()
    if root:
        path = root / "usr/bin/ffmpeg"
        if path.is_file() and not path.is_symlink():
            return str(path)
        if is_flatpak():
            runtime_ffmpeg = Path("/usr/bin/ffmpeg")
            return str(runtime_ffmpeg) if runtime_ffmpeg.is_file() else None
        return None
    return shutil.which("ffmpeg")  # Checkout only; an AppImage never falls back to the host.


def import_mpv():
    root = appdir()
    if root is None:
        return importlib.import_module("mpv")
    candidates = [root / "usr/lib/libmpv.so.2"]
    if is_flatpak():
        candidates.append(root / "lib/libmpv.so.2")
    library = next((path for path in candidates if path.is_file()), None)
    if library is None:
        if is_flatpak():
            return importlib.import_module("mpv")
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
