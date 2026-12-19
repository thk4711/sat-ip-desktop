"""Stage an explicit public source payload, never private repository artifacts."""
from pathlib import Path
import shutil
import sys
import hashlib
import json
import subprocess


SHARED = ("__init__", "audio", "backend", "satellites", "errors",
          "state", "timeshift", "ts_utils", "capture", "rolling", "lifecycle", "discovery")
DESKTOP = ("__init__", "__main__", "backup", "config", "dialogs", "gui", "guide_dialog", "i18n",
           "logos", "playback", "player", "stream", "updates",
           "video", "backend", "demo", "resources", "local_backend", "backend_guardian",
           "receiver", "preferences_pages", "receiver_gui", "languages", "discovery",
           "appearance", "epg", "widgets", "timeshift", "timeshift_storage", "timeshift_worker",
           "desktop_entry", "desktop_services", "qt_messages")
PACKAGING = ("AppRun", "Dockerfile", "Dockerfile.aarch64", "README.md",
             "requirements-appimage.txt", "requirements-appimage-aarch64.txt", "fonts.conf",
             "satip-desktop.desktop", "build-appimage.sh", "build-flatpak.sh",
             "build-in-container.sh", "stage-source.py", "collect-libraries.py", "patch-tvheadend.py",
             "version.py", "source-pins.json", "collect-sources.py", "verify-release.py",
             "Dockerfile.runtime", "build-runtime.py")


def stage(root, target):
    files = [root / "LICENSE"]
    files += [root / "src/satip_desktop/core" / f"{module}.py" for module in SHARED]
    files += [root / "src/satip_desktop" / (module + ".py") for module in DESKTOP]
    files += [root / "src/satip_desktop/assets/satip-desktop.svg"]
    files += sorted(p for p in (root / "src/satip_desktop/assets/icons").rglob("*") if p.is_file())
    files += sorted(p for p in (root / "src/satip_desktop/translations").glob("*") if p.is_file())
    files += [root / "packaging" / name for name in PACKAGING]
    files += sorted(p for p in (root / "packaging/flatpak").rglob("*") if p.is_file())
    files += [root / "doc/architecture.md"]
    files += [root / "doc/release-notes.md"]
    files += sorted(p for p in (root / "licenses").rglob("*") if p.is_file())
    files += [root / "THIRD_PARTY.md", root / "MANIFEST.in"]
    files += sorted((root / "scripts").glob("*.sh"))
    files += sorted((root / "scripts").glob("*.py"))
    files += sorted((root / "tests").glob("*.py"))
    files += [root / ".github/workflows" / name for name in ("checks.yml", "release.yml")]
    files += [root / "validation" / name for name in
              ("smoke_playback.py", "smoke_timeshift.py", "check_receiver_api.py", "check_theme.py",
               "check_gui_redesign.py", "check_preferences.py", "check-appimage.sh",
               "Dockerfile.clean-runtime", "README.md")]
    files += [root / name for name in ("README.md", "LICENSE", "pyproject.toml")]
    hashes = {}
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing or linked source file")
        dest = target / path.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        hashes[path.relative_to(root).as_posix()] = hashlib.sha256(dest.read_bytes()).hexdigest()
    try:
        revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=root, text=True, capture_output=True)
    except FileNotFoundError:
        # Building from an unpacked source archive does not require Git.
        revision = status = None
    source_id = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    (target / "source-manifest.json").write_text(json.dumps({
        "revision": revision.stdout.strip() if revision and revision.returncode == 0 else None,
        "checkout_dirty": bool(status.stdout.strip()) if status and status.returncode == 0 else None,
        "source_id": source_id, "sha256": hashes}, indent=2) + "\n")


if __name__ == "__main__":
    stage(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
