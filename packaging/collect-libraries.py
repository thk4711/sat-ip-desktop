"""Resolve native dependency closure while retaining host graphics/base libraries."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


HOST = re.compile(r"^(?:ld-linux|lib(?:c|m|pthread|dl|rt|resolv|util)\.so|libnss_|lib(?:GL|EGL|GLX|GLdispatch|GLES|drm|gbm))")


def prune_qt(pyside):
    for unused in (pyside / "Qt/qml", pyside / "Qt/libexec"):
        if unused.is_dir():
            shutil.rmtree(unused)  # Qt Widgets uses neither QML nor WebEngine helper executables.
    modules = {"QtCore", "QtGui", "QtWidgets", "QtOpenGL", "QtOpenGLWidgets", "QtTest", "QtDBus"}
    for extension in pyside.glob("Qt*.so"):
        if extension.name.split(".", 1)[0] not in modules:
            extension.unlink()
    plugins = {
        "platforms": {"libqxcb.so", "libqwayland.so", "libqwayland-generic.so", "libqwayland-egl.so", "libqoffscreen.so", "libqminimal.so"},
        "imageformats": {"libqjpeg.so", "libqsvg.so", "libqico.so", "libqgif.so"},
        "iconengines": None, "xcbglintegrations": None,
        "platformthemes": {"libqxdgdesktopportal.so"},
        "wayland-decoration-client": None, "wayland-graphics-integration-client": None,
        "wayland-shell-integration": None}
    for folder in (pyside / "Qt/plugins").iterdir():
        if folder.is_dir() and folder.name not in plugins:
            shutil.rmtree(folder)  # Only freshly staged wheel payload, never checkout files.
        elif folder.is_dir() and plugins[folder.name] is not None:
            for plugin in folder.glob("*.so"):
                if plugin.name not in plugins[folder.name]:
                    plugin.unlink()
    for name in ("libqxcb.so", "libqwayland.so"):
        if not (pyside / "Qt/plugins/platforms" / name).is_file():
            raise ValueError("Missing required Qt platform plugin: " + name)
    if not (pyside / "Qt/plugins/platformthemes/libqxdgdesktopportal.so").is_file():
        raise ValueError("Missing required Qt desktop theme plugin: libqxdgdesktopportal.so")


def collect(app):
    destination = app / "usr/lib"
    records, excluded, visited = {}, set(), set()
    pyside = app / "usr/lib/python3.13/site-packages/PySide6"
    prune_qt(pyside)
    qt_libraries = pyside / "Qt/lib"
    # Every ELF module/plugin must be checked, not just the launcher executable.
    pending = []
    for path in app.rglob("*"):
        if path.is_file() and not path.is_relative_to(qt_libraries):
            with path.open("rb") as stream:
                if stream.read(4) == b"\x7fELF":
                    pending.append(path)
    pending += [Path("/usr/lib/x86_64-linux-gnu/libmpv.so.2")]
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        visited.add(path)
        if not path.is_relative_to(app):
            name = path.name
            if HOST.match(name):
                excluded.add(name)
                continue
            target = destination / name
            if not target.exists():
                shutil.copy2(path.resolve(), target)
            records[name] = {"origin": str(path), "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}
            # Include the package's reviewed copyright notice without collisions.
            owner = subprocess.run(["dpkg-query", "-S", str(path)], text=True, capture_output=True)
            if owner.returncode == 0:
                package = owner.stdout.split(": ", 1)[0].split(":", 1)[0]
                notice = Path("/usr/share/doc") / package / "copyright"
                if notice.is_file():
                    shutil.copy2(notice, app / "usr/share/licenses" / (package + ".txt"))
        environment = {**os.environ, "LD_LIBRARY_PATH": str(destination) + ":" +
                       str(app / "usr/lib/python3.13/site-packages/PySide6/Qt/lib")}
        output = subprocess.run(["ldd", str(path)], capture_output=True, text=True, env=environment)
        for line in output.stdout.splitlines():
            if "=> not found" in line:
                raise ValueError("Unresolved native dependency: " + line.strip())
            match = re.search(r"=> (/[^ ]+)", line)
            if match:
                candidate = Path(match[1])
                pending.append(candidate)
    for library in qt_libraries.glob("*.so*"):
        if library not in visited and library.is_file():
            library.unlink()
    (app / "usr/share/satip-desktop/native-inventory.json").write_text(
        json.dumps({"bundled": records, "host": sorted(excluded)}, indent=2) + "\n")
    # python-mpv's find_library needs an unversioned development-style lookup.
    (destination / "libmpv.so").symlink_to("libmpv.so.2")


if __name__ == "__main__":
    collect(Path(sys.argv[1]).resolve())
