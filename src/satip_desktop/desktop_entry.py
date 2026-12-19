"""Application identity and explicitly requested, per-user desktop integration."""
import os
from pathlib import Path


def icon_path():
    return Path(__file__).resolve().parent / "assets/satip-desktop.svg"


def configure_application(app):
    from PySide6.QtGui import QIcon
    app.setDesktopFileName(os.environ.get("FLATPAK_ID") or "satip-desktop")
    app.setApplicationDisplayName("SAT-IP Desktop")
    app.setWindowIcon(QIcon(str(icon_path())))


def quote_exec(path):
    # Desktop Entry string escaping is applied before Exec argument escaping.
    slash = chr(92)
    escapes = {slash: slash * 4, chr(34): slash * 2 + chr(34),
               "$": slash * 2 + "$", "`": slash * 2 + "`", "%": "%%"}
    return '"' + "".join(escapes.get(char, char) for char in str(path)) + '"'


def install_desktop_entry(image):
    image = Path(image).resolve(strict=True)
    if not image.is_file() or not os.access(image, os.X_OK):
        raise ValueError("The AppImage must be an executable file")
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    if not data.is_absolute():
        raise ValueError("XDG_DATA_HOME must be an absolute path")
    if any(ord(char) < 32 for char in str(image) + str(data)):
        raise ValueError("Desktop integration paths cannot contain control characters")
    launcher = data / "applications/satip-desktop.desktop"
    icon = data / "icons/hicolor/scalable/apps/satip-desktop.svg"
    entry = ("[Desktop Entry]\nType=Application\nName=SAT-IP Desktop\n"
             "Comment=Watch free-to-air satellite television through a SAT-IP tuner\n"
             "Comment[de]=Frei empfangbares Satellitenfernsehen über einen SAT-IP-Tuner ansehen\n"
             f"Exec={quote_exec(image)}\nIcon=satip-desktop\nTerminal=false\n"
             "Categories=AudioVideo;Video;TV;\nStartupWMClass=satip-desktop\n")
    payloads = ((icon, icon_path().read_bytes()), (launcher, entry.encode("utf-8")))
    # Never replace an existing, potentially user-edited launcher or icon.
    for path, content in payloads:
        if path.is_symlink() or (path.exists() and path.read_bytes() != content):
            raise ValueError(f"Refusing to replace existing desktop integration file: {path}")
    for path, content in payloads:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(content)
    return launcher
