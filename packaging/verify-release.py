"""Verify release asset integrity and source coverage without running the app."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile


REQUIRED = {"desktop-build-sources.tar.gz", "third-party-sources.tar.gz",
            "LICENSES.tar.gz", "dependency-sources.json", "THIRD_PARTY.md",
            "BUILD-PACKAGES.txt", "requirements-appimage.txt", "source-manifest.json"}
BACKEND_SOURCES = {
    "tvheadend.tar.gz": "0ced1ea6ce8b78ac9bfc7e6e8cdc908a57840d25276b5248039661483faad705",
    "runtime-sources.tar.gz": "e27ea3c837e9c660e1a9a2993b673ae93bbb53077330efba8654031e302d4e8e",
}


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def archive_hashes(path):
    hashes = {}
    with tarfile.open(path) as archive:
        for member in archive:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or member.issym() or member.islnk():
                raise ValueError("Unsafe release archive member: " + member.name)
            if member.isfile():
                key = name.as_posix()
                if key in hashes:
                    raise ValueError("Duplicate archive member: " + key)
                with archive.extractfile(member) as stream:
                    hashes[key] = digest(stream)
    return hashes


def verify(output, checkout=None, release=False):
    checksums = {}
    for line in (output / "SHA256SUMS").read_text().splitlines():
        checksum, name = line.split(maxsplit=1)
        name = name.lstrip(" *")
        if PurePosixPath(name).name != name or name in checksums:
            raise ValueError("Unsafe or duplicate checksum filename")
        with (output / name).open("rb") as stream:
            if digest(stream) != checksum:
                raise ValueError("Release checksum mismatch: " + name)
        checksums[name] = checksum
    if not REQUIRED <= checksums.keys() or len([n for n in checksums if n.endswith(".AppImage")]) != 1:
        raise ValueError("Missing required release assets")
    manifest = json.loads((output / "source-manifest.json").read_text())
    source_id = hashlib.sha256(json.dumps(manifest["sha256"], sort_keys=True).encode()).hexdigest()
    if source_id != manifest["source_id"]:
        raise ValueError("Invalid application source identity")
    application = archive_hashes(output / "desktop-build-sources.tar.gz")
    for name, checksum in {**manifest["sha256"], **BACKEND_SOURCES}.items():
        if application.get(name) != checksum:
            raise ValueError("Application source archive mismatch: " + name)
    with (output / "source-manifest.json").open("rb") as stream:
        if application.get("source-manifest.json") != digest(stream):
            raise ValueError("Archived source manifest mismatch")
    dependencies = json.loads((output / "dependency-sources.json").read_text())
    if dependencies.get("schema") != 1 or not dependencies.get("debian_binaries") or not dependencies.get("upstream_sources"):
        raise ValueError("Missing dependency source inventory")
    sources = {(r["package"], r["version"]) for r in dependencies["debian_sources"]}
    for binary in dependencies["debian_binaries"]:
        if (binary["source"], binary["source_version"]) not in sources:
            raise ValueError("Missing Debian source for " + binary["package"])
    third_party = archive_hashes(output / "third-party-sources.tar.gz")
    records = [f for s in dependencies["debian_sources"] for f in s["files"]] + dependencies["upstream_sources"]
    for record in records:
        if third_party.get(record["path"]) != record["sha256"]:
            raise ValueError("Dependency source archive mismatch: " + record["path"])
    runtime = dependencies["runtime_build"]
    image = next(output / n for n in checksums if n.endswith(".AppImage"))
    zsync_files = [n for n in checksums if n.endswith(".AppImage.zsync")]
    if zsync_files:
        if zsync_files != [image.name + ".zsync"]:
            raise ValueError("Mismatched .zsync delta metadata filename")
        header = (output / zsync_files[0]).read_bytes()[:4096]
        if not header.startswith(b"zsync:") or f"Filename: {image.name}".encode() not in header:
            raise ValueError("Invalid .zsync delta metadata header")
    with image.open("rb") as stream:
        if hashlib.sha256(stream.read(runtime["runtime_size"])).hexdigest() != runtime["runtime_sha256"]:
            raise ValueError("AppImage runtime/source identity mismatch")
    with tarfile.open(output / "third-party-sources.tar.gz") as archive:
        with archive.extractfile("runtime/runtime-build-sources.tar.gz") as nested:
            with tarfile.open(fileobj=nested, mode="r:gz") as runtime_archive:
                for name, checksum in runtime["files"].items():
                    with runtime_archive.extractfile(name) as stream:
                        if digest(stream) != checksum:
                            raise ValueError("Runtime dependency source mismatch: " + name)
    with (output / "dependency-sources.json").open("rb") as stream:
        if third_party.get("dependency-sources.json") != digest(stream):
            raise ValueError("Archived dependency manifest mismatch")
    licences = archive_hashes(output / "LICENSES.tar.gz")
    for name in ("licenses/THIRD_PARTY.md", "licenses/common/GPL-3", "licenses/common/LGPL-3",
                 "licenses/satip-desktop-MIT.txt", "licenses/python3.13-PSF.txt",
                 "licenses/tvheadend.txt", "licenses/AppImage-runtime-MIT.txt",
                 "licenses/adwaita-icon-theme.txt"):
        if name not in licences:
            raise ValueError("Missing release licence text: " + name)
    for binary in dependencies["debian_binaries"]:
        name = "licenses/" + binary["package"].replace(":", "_") + ".txt"
        if name not in licences:
            raise ValueError("Missing Debian licence notice: " + name)
    if checkout:
        for name, checksum in manifest["sha256"].items():
            with (checkout / name).open("rb") as stream:
                if digest(stream) != checksum:
                    raise ValueError("Checkout/source mismatch: " + name)
    if release:
        if not checkout:
            raise ValueError("--release requires --checkout")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=checkout, text=True).strip()
        if manifest["revision"] != revision or manifest["checkout_dirty"] is not False or dirty:
            raise ValueError("Release must match a clean committed checkout")
    return source_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--release", action="store_true")
    args = parser.parse_args()
    print("Release assets/source coverage verified:", verify(args.output, args.checkout, args.release))
