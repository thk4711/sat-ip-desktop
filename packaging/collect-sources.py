"""Collect exact Debian sources and pinned wheel sources; fail on missing notices.

Run inside the builder after native dependency pruning. This inventories source
coverage, not a legal opinion or a promise of byte-identical rebuilds.
"""
import hashlib
import importlib.metadata
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request


SEEDS = ("python3.13", "python3.13-minimal", "libpython3.13-stdlib",
         "libpython3.13-minimal", "ffmpeg", "fonts-dejavu-core",
         "fonts-cantarell", "dtv-scan-tables")
QT_MODULES = {
    "Core": "qtbase", "Concurrent": "qtbase", "DBus": "qtbase",
    "Gui": "qtbase", "Network": "qtbase", "OpenGL": "qtbase",
    "OpenGLWidgets": "qtbase", "PrintSupport": "qtbase", "Sql": "qtbase",
    "Test": "qtbase", "Widgets": "qtbase", "XcbQpa": "qtbase", "Xml": "qtbase",
    "Svg": "qtsvg", "WaylandClient": "qtwayland", "WlShellIntegration": "qtwayland",
    "Designer": "qttools", "DesignerComponents": "qttools", "Help": "qttools",
    "UiTools": "qttools", "ShaderTools": "qtshadertools",
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("Command failed: " + " ".join(args) + "\n" + result.stdout + result.stderr)
    return result.stdout


def owner(path):
    # Debian usrmerge ownership can use either spelling. Never guess a package.
    choices = [str(path), str(path.resolve())]
    choices += [p[4:] for p in choices[:] if p.startswith(("/usr/lib/", "/usr/bin/"))]
    for choice in choices:
        result = subprocess.run(["dpkg-query", "-S", choice], capture_output=True, text=True)
        if result.returncode == 0:
            packages = {line.split(": ", 1)[0] for line in result.stdout.splitlines()
                        if ": " in line and not line.startswith("diversion ")}
            if len(packages) == 1:
                return packages.pop()
    raise ValueError("No unique Debian package owner for " + str(path))


def dsc_files(path):
    text = path.read_text()
    match = re.search(r"^Checksums-Sha256:\n((?:[ \t].*\n)+)", text, re.MULTILINE)
    if not match:
        raise ValueError("Missing SHA256 source checksums: " + str(path))
    records = []
    for line in match[1].splitlines():
        checksum, size, name = line.split()
        if PurePosixPath(name).name != name or name in (".", ".."):
            raise ValueError("Unsafe Debian source filename")
        candidate = path.parent / name
        if candidate.stat().st_size != int(size) or digest(candidate) != checksum:
            raise ValueError("Debian source checksum mismatch: " + name)
        records.append(candidate)
    return [path, *records]


def download(pin, cache):
    path = cache / pin["name"]
    if not path.is_file() or digest(path) != pin["sha256"]:
        temporary = path.with_suffix(path.suffix + ".download")
        with urllib.request.urlopen(pin["url"], timeout=120) as response, temporary.open("wb") as out:
            shutil.copyfileobj(response, out)
        if digest(temporary) != pin["sha256"]:
            raise ValueError("Upstream source checksum mismatch: " + pin["name"])
        temporary.replace(path)
    return path


def copy_notices(archive, destination):
    count = 0
    with tarfile.open(archive) as source:
        for member in source:
            name = PurePosixPath(member.name)
            if not member.isfile() or not (
                    name.name.lower().startswith(("license", "licence", "copying", "copyright", "notice"))
                    or "LICENSES" in name.parts):
                continue
            if name.is_absolute() or ".." in name.parts or member.size > 8 * 1024 * 1024:
                raise ValueError("Unsafe source notice: " + member.name)
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as stream, path.open("wb") as out:
                shutil.copyfileobj(stream, out)
            count += 1
    return count


def check_qt_sources(pyside, pins):
    expected = pins["qt_version"]
    for package in ("PySide6-Essentials", "shiboken6"):
        distributions = list(importlib.metadata.distributions(path=[str(pyside.parent)]))
        version = next(d.version for d in distributions if
                       d.metadata["Name"].lower().replace("_", "-") == package.lower())
        if version != expected:
            raise ValueError("Wheel/source version mismatch for " + package)
    for path in (pyside / "Qt/lib").glob("libQt6*.so*"):
        match = re.match(r"libQt6([A-Za-z0-9]+)\.so", path.name)
        module = match[1] if match else ""
        if module not in QT_MODULES and not module.startswith(("Qml", "Quick")):
            raise ValueError("No pinned source mapping for Qt library: " + path.name)
    for path in (pyside / "Qt/lib").glob("libicu*.so*"):
        if not path.name.endswith(".so.73"):
            raise ValueError("Review ICU source pin for " + path.name)


def collect(app, source, cache, output):
    licences = app / "usr/share/licenses"
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    pins = json.loads((source / "packaging/source-pins.json").read_text())
    pyside = app / "usr/lib/python3.13/site-packages/PySide6"
    check_qt_sources(pyside, pins)
    native = json.loads((app / "usr/share/satip-desktop/native-inventory.json").read_text())
    packages = set(SEEDS)
    for record in native["bundled"].values():
        packages.add(owner(Path(record["origin"])))
    # Include full common texts: Debian copyright files often refer to these.
    shutil.copytree("/usr/share/common-licenses", licences / "common", dirs_exist_ok=True)
    shutil.copytree(source / "licenses", licences / "satip-desktop", dirs_exist_ok=True)
    shutil.copy2(source / "THIRD_PARTY.md", licences / "THIRD_PARTY.md")
    binaries, sources = [], {}
    run("apt-get", "update")
    for package in sorted(packages):
        fields = run("dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}", package).split("\t")
        binary, version, source_name, source_version = fields
        notice = Path("/usr/share/doc") / binary.split(":")[0] / "copyright"
        if not notice.is_file():
            raise ValueError("Missing Debian copyright notice: " + binary)
        shutil.copy2(notice, licences / (binary.replace(":", "_") + ".txt"))
        binaries.append(dict(package=binary, version=version, source=source_name, source_version=source_version))
        key = (source_name, source_version)
        if key not in sources:
            folder = cache / "debian" / (source_name + "-" + hashlib.sha256(source_version.encode()).hexdigest()[:12])
            folder.mkdir(parents=True, exist_ok=True)
            # APT verifies against signed repository metadata. Exact versions only;
            # no fallback to latest if the installed version has disappeared.
            print("Collecting Debian source:", source_name, source_version, flush=True)
            run("apt-get", "source", "--download-only", "--only-source", source_name + "=" + source_version, cwd=folder)
            dsc = list(folder.glob("*.dsc"))
            if len(dsc) != 1:
                raise ValueError("Expected exactly one .dsc for " + source_name)
            files = dsc_files(dsc[0])
            sources[key] = dict(package=source_name, version=source_version, files=[
                dict(path=p.relative_to(cache).as_posix(), sha256=digest(p), size=p.stat().st_size) for p in files])
    archives = []
    upstream = cache / "upstream"
    upstream.mkdir(exist_ok=True)
    for pin in pins["archives"]:
        if pin.get("runtime"):
            continue  # Built and inventoried in the dedicated Alpine container.
        print("Collecting upstream source:", pin["name"], flush=True)
        path = download(pin, upstream)
        if not copy_notices(path, licences / "upstream" / pin["name"]):
            raise ValueError("No source licence notices found: " + pin["name"])
        archives.append({**pin, "path": path.relative_to(cache).as_posix(), "size": path.stat().st_size})
    runtime = Path("/build/runtime-release")
    runtime_folder = cache / "runtime"
    runtime_folder.mkdir(exist_ok=True)
    runtime_archive = runtime_folder / "runtime-build-sources.tar.gz"
    shutil.copy2(runtime / runtime_archive.name, runtime_archive)
    shutil.copytree(runtime / "runtime-licenses", licences / "runtime-dependencies", dirs_exist_ok=True)
    runtime_build = json.loads((runtime / "runtime-build.json").read_text())
    archives.append(dict(name=runtime_archive.name, path=runtime_archive.relative_to(cache).as_posix(),
                         sha256=digest(runtime_archive), size=runtime_archive.stat().st_size))
    manifest = dict(schema=1, debian_binaries=binaries, debian_sources=list(sources.values()),
                    upstream_sources=archives, runtime_build=runtime_build,
                    review="Source coverage checked mechanically; review THIRD_PARTY.md before publication.")
    target = output / "dependency-sources.json"
    target.write_text(json.dumps(manifest, indent=2) + "\n")
    shutil.copy2(target, app / "usr/share/satip-desktop/dependency-sources.json")
    with tarfile.open(output / "third-party-sources.tar.gz", "w:gz") as archive:
        for record in [f for s in sources.values() for f in s["files"]] + archives:
            archive.add(cache / record["path"], arcname=record["path"], recursive=False)
        archive.add(target, arcname=target.name)
        archive.add(source / "THIRD_PARTY.md", arcname="THIRD_PARTY.md")
        archive.add(source / "packaging/source-pins.json", arcname="source-pins.json")
    with tarfile.open(output / "LICENSES.tar.gz", "w:gz") as archive:
        archive.add(licences, arcname="licenses")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit("Usage: collect-sources.py APPDIR SOURCE CACHE OUTPUT")
    collect(*(Path(value).resolve() for value in sys.argv[1:]))
