"""Resolve native dependency closure while retaining host graphics/base libraries."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys


MAX_GLIBC = (2, 36)
MAX_GLIBC_BY_ARCH = {
    "x86_64": (2, 36),
    "aarch64": (2, 41),
}
MULTIARCH_BY_ARCH = {
    "x86_64": "x86_64-linux-gnu",
    "aarch64": "aarch64-linux-gnu",
}
HOST = re.compile(
    r"^(?:ld-linux|lib(?:c|m|pthread|dl|rt|resolv|util|stdc\+\+|gcc_s|z|expat)\.so"
    r"|libnss_|lib(?:GL|EGL|GLX|GLdispatch|GLES|drm|gbm)"
    r"|libwayland-(?:client|server)\.so"
    r"|libX11(?:-xcb)?\.so|libXext\.so"
    r"|libxcb(?:-(?:dri2|dri3|glx|present|randr|shm|sync|xfixes))?\.so)"
)
# Hardware-decoding loader libraries must match the host's Mesa/GPU drivers when
# installed, while remaining available as per-library fallbacks on minimal hosts.
FALLBACK = re.compile(
    r"^(?:libva(?:-drm|-wayland|-x11)?|libvdpau|libvulkan)\.so"
)


def parse_version(text):
    return tuple(int(part) for part in text.split("."))


def check_glibc_ceiling(app, ceiling=MAX_GLIBC):
    highest = None
    offenders = []
    for path in sorted(app.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        output = subprocess.run(["readelf", "-V", str(path)], capture_output=True, text=True, check=True).stdout
        versions = re.findall(r"GLIBC_([0-9]+(?:\.[0-9]+)+)", output)
        if not versions:
            continue
        top = max(versions, key=parse_version)
        if highest is None or parse_version(top) > parse_version(highest):
            highest = top
        if parse_version(top) > ceiling:
            offenders.append(f"{path.name}: GLIBC_{top}")
    if offenders:
        limit = ".".join(str(part) for part in ceiling)
        raise ValueError(f"ELF exceeds glibc {limit} baseline: " + ", ".join(offenders[:5]))
    return highest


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
    fallback_root = destination / "fallback"
    records, excluded, fallbacks, visited = {}, set(), set(), set()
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
    arch = os.environ.get("TARGET_ARCH") or platform.machine()
    multiarch = MULTIARCH_BY_ARCH.get(arch)
    if not multiarch:
        raise ValueError("Unsupported target architecture: " + str(arch))
    pending += [Path(f"/usr/lib/{multiarch}/libmpv.so.2")]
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
            if FALLBACK.match(name):
                target_dir = fallback_root / name
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / name
                fallbacks.add(name)
            else:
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
    ceiling = MAX_GLIBC_BY_ARCH.get(arch, MAX_GLIBC)
    max_glibc = check_glibc_ceiling(app, ceiling=ceiling)
    (app / "usr/share/satip-desktop/native-inventory.json").write_text(
        json.dumps({"max_glibc": max_glibc, "bundled": records,
                    "fallback": sorted(fallbacks), "host": sorted(excluded)}, indent=2) + "\n")
    # python-mpv's find_library needs an unversioned development-style lookup.
    (destination / "libmpv.so").symlink_to("libmpv.so.2")


if __name__ == "__main__":
    collect(Path(sys.argv[1]).resolve())
