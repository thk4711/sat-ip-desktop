"""Build the AppImage launcher and retain sources for every static dependency."""
import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request

ALPINE_DISTFILES_MIRROR = "https://distfiles.alpinelinux.org/distfiles/v3.21"


def command(*args, cwd=None, env=None):
    subprocess.run(args, cwd=cwd, env=env, check=True)


def prefetch_alpine_mirror(recipe, distfiles_cache):
    """Prefetch missing remote APKBUILD distfiles from Alpine's official mirror, verified by SHA-512."""
    expected = {}
    sums_text = subprocess.check_output(
        ["bash", "-c", '. ./APKBUILD; printf "%s\n" "$sha512sums"'],
        cwd=recipe, text=True)
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            expected[parts[1]] = parts[0]
    sources_text = subprocess.check_output(
        ["bash", "-c", '. ./APKBUILD; for s in $source; do printf "%s\n" "$s"; done'],
        cwd=recipe, text=True)
    for entry in sources_text.splitlines():
        entry = entry.strip()
        if not entry:
            continue
        if "::" in entry:
            name, uri = entry.split("::", 1)
        else:
            uri = entry
            name = uri.rsplit("/", 1)[-1]
        if not uri.startswith(("http://", "https://", "ftp://")):
            continue
        if Path(name).name != name or name not in expected:
            continue
        target = distfiles_cache / name
        if target.is_file():
            continue
        mirror_url = f"{ALPINE_DISTFILES_MIRROR}/{name}"
        part = distfiles_cache / (name + ".mirror.part")
        try:
            with urllib.request.urlopen(mirror_url, timeout=30) as response, part.open("wb") as dst:
                shutil.copyfileobj(response, dst)
            with part.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha512").hexdigest()
            if actual == expected[name]:
                part.replace(target)
                print(f"Prefetched verified Alpine distfile: {name}")
            else:
                part.unlink(missing_ok=True)
        except (urllib.error.URLError, TimeoutError, OSError):
            part.unlink(missing_ok=True)


def installed_packages():
    packages = {}
    for block in Path("/lib/apk/db/installed").read_text().split("\n\n"):
        record = {}
        for line in block.splitlines():
            if len(line) > 1 and line[1] == ":" and line[0] in "PVo":
                record[line[0]] = line[2:]
        if "P" in record:
            packages[record["P"] + "-" + record["V"]] = record
    return packages


def build(source, output):
    helper = runpy.run_path(str(source / "packaging/collect-sources.py"))
    pins = json.loads((source / "packaging/source-pins.json").read_text())["archives"]
    output.mkdir(parents=True, exist_ok=True)
    cache = output / "downloads"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="satip-runtime-", dir="/work") as temporary:
        work = Path(temporary)
        files = {}
        for pin in pins:
            if pin.get("runtime"):
                archive = helper["download"](pin, cache)
                files[pin["name"]] = archive
                with tarfile.open(archive) as stream:
                    stream.extractall(work, filter="data")
        aports = next(work.glob("aports-*"))
        package_records = installed_packages()
        origins = {}
        for path in ("/usr/lib/libc.a", "/usr/lib/libz.a", "/usr/lib/libzstd.a", "/usr/lib/libmimalloc.a"):
            result = subprocess.check_output(["apk", "info", "--who-owns", path], text=True)
            owner = result.strip().split(" owned by ", 1)[1]
            record = package_records[owner]
            origins[record["o"]] = record["V"]
        distfiles_cache = output / "distfiles"
        distfiles_cache.mkdir(exist_ok=True)
        previous_archive = output / "runtime-build-sources.tar.gz"
        if previous_archive.is_file():
            with tarfile.open(previous_archive) as previous:
                for member in previous:
                    if member.isfile() and member.name.startswith("distfiles/"):
                        name = Path(member.name).name
                        target = distfiles_cache / name
                        if member.name == "distfiles/" + name and not target.exists():
                            with previous.extractfile(member) as src, target.open("wb") as dst:
                                shutil.copyfileobj(src, dst)
        distfiles = work / "distfiles"
        distfiles.mkdir()
        environment = {**os.environ, "SRCDEST": str(distfiles_cache), "REPODEST": str(work / "packages")}
        for origin, version in sorted(origins.items()):
            recipes = [aports / section / origin for section in ("main", "community")
                       if (aports / section / origin / "APKBUILD").is_file()]
            if len(recipes) != 1:
                raise ValueError("Missing unique Alpine source recipe for " + origin)
            recipe = recipes[0]
            recipe_version = subprocess.check_output(
                ["bash", "-c", ". ./APKBUILD; printf '%s-r%s' \"$pkgver\" \"$pkgrel\""],
                cwd=recipe, text=True)
            if recipe_version != version:
                raise ValueError("Alpine package/source mismatch: " + origin + " " + version + " != " + recipe_version)
            prefetch_alpine_mirror(recipe, distfiles_cache)
            command("abuild", "-F", "fetch", "verify", cwd=recipe, env=environment)
            names = subprocess.check_output(
                ["bash", "-c", ". ./APKBUILD; printf '%s\n' \"$sha512sums\""],
                cwd=recipe, text=True)
            for line in names.splitlines():
                parts = line.split()
                if len(parts) == 2 and (distfiles_cache / parts[1]).is_file():
                    shutil.copy2(distfiles_cache / parts[1], distfiles / parts[1])
        runtime = next(work.glob("type2-runtime-*"))
        runtime_pin = next(pin for pin in pins if pin["name"] == "runtime-sources.tar.gz")
        runtime_revision = runtime_pin["url"].rsplit("/", 1)[1]
        (runtime / "src/runtime/version").write_text(
            "https://github.com/AppImage/type2-runtime/commit/" + runtime_revision)
        fuse = next(work.glob("fuse-3.*"))
        squash = next(work.glob("squashfuse-*"))
        command("patch", "-p1", "-i", str(runtime / "patches/libfuse/mount.c.diff"), cwd=fuse)
        command("meson", "setup", "build", "--prefix=/usr", "--default-library=static",
                "-Dexamples=false", "-Dtests=false", cwd=fuse)
        command("ninja", "-C", "build", "-j4", "install", cwd=fuse)
        command("./autogen.sh", cwd=squash)
        command("./configure", "LDFLAGS=-static", cwd=squash)
        command("make", "-j4", cwd=squash)
        command("make", "install", cwd=squash)
        headers = Path("/usr/local/include/squashfuse")
        headers.mkdir(parents=True, exist_ok=True)
        for path in squash.glob("*.h"):
            shutil.copy2(path, headers / path.name)
        arch = os.environ.get("TARGET_ARCH") or platform.machine()
        if arch not in ("x86_64", "aarch64"):
            raise ValueError("Unsupported AppImage runtime architecture: " + arch)
        command("bash", "scripts/build-runtime.sh", cwd=runtime)
        binary = runtime / f"out/runtime-{arch}"
        shutil.copy2(binary, output / "runtime")
        source_archive = output / "runtime-build-sources.tar.gz"
        collected = {**files, **{"distfiles/" + p.name: p for p in distfiles.iterdir() if p.is_file()}}
        manifest = dict(
            runtime_sha256=helper["digest"](binary), runtime_size=binary.stat().st_size,
            runtime_arch=arch, runtime_revision=runtime_revision,
            alpine_origins=origins,
            installed_packages=list(package_records.values()),
            files={name: helper["digest"](path) for name, path in collected.items()},
            build="packaging/Dockerfile.runtime and packaging/build-runtime.py in desktop-build-sources.tar.gz",
        )
        (output / "runtime-build.json").write_text(json.dumps(manifest, indent=2) + "\n")
        notices = output / "runtime-licenses"
        notices.mkdir(exist_ok=True)
        for name, path in collected.items():
            if tarfile.is_tarfile(path):
                helper["copy_notices"](path, notices / Path(name).name)
        with tarfile.open(source_archive, "w:gz") as archive:
            for name, path in collected.items():
                archive.add(path, arcname=name, recursive=False)
            archive.add(output / "runtime-build.json", arcname="runtime-build.json")
        # The primary runtime source is also included in the desktop archive.
        shutil.copy2(files["runtime-sources.tar.gz"], output / "runtime-sources.tar.gz")
        command("chown", "-R", os.environ.get("OUTPUT_UID", "0") + ":" +
                os.environ.get("OUTPUT_GID", "0"), str(output))


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
